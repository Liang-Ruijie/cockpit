import json

import pytest

from app.core import config
from app.services import model_client, v2_repository as repo


def send(client, text, **kwargs):
    response = client.post("/api/v2/runs", json={"user_input": text, **kwargs})
    assert response.status_code == 200, response.text
    return response.json()


def test_fast_path_skips_model_initialization_and_records_timing(client, monkeypatch):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "MODEL_API_KEY", "")

    def unexpected():
        pytest.fail("Fast path must not initialize the model")

    monkeypatch.setattr(model_client, "get_model_client", unexpected)
    for options in ({}, {"network_off": True}):
        run = send(client, "空调调到 22 度", **options)
        task = run["tasks"][0]
        assert task["route"] == run["route"] == "edge_fast_path"
        assert task["evidence_status"] in {"verified", "unchanged"}
        assert task["duration_ms"] >= 0
        trace = client.get(f"/api/v2/runs/{run['run_id']}/trace.jsonl")
        header, event = [json.loads(line) for line in trace.text.splitlines()]
        assert header["schema_version"] == "2"
        assert event["route"] == task["route"]
        assert event["duration_ms"] == task["duration_ms"]
        assert event["task"]["task_id"] == task["task_id"]


@pytest.mark.parametrize("text", [
    "好冷啊", "别开空调", "别把空调调到 22 度", "如果下雨就开雨刮",
    "电量低于 20% 提醒我", "如果有人上车，空调调到 22 度，顺路找家咖啡店",
    "空调调到 22 度，前提是找到咖啡店", "取消打开尾门", "有人说打开尾门",
    "空调调到 22 度，顺路找咖啡店成功才可以调", "空调调到 22 度吗", "后排空调调到 22 度然后随口聊聊",
])
def test_ambiguous_negative_or_conditional_text_never_writes(client, text):
    before = client.get("/api/v2/state").json()
    result = send(client, text)
    assert result["tasks"][0]["status"] == "needs_clarification"
    assert result["tasks"][0]["confirmation"] is None
    assert client.get("/api/v2/state").json() == before


def test_already_satisfied_does_not_write_again(client, monkeypatch):
    def unexpected(*args):
        pytest.fail("Unchanged targets must not write state again")

    monkeypatch.setattr(repo, "save_state", unexpected)
    task = send(client, "后排空调调到 26 度")["tasks"][0]
    assert task["evidence_status"] == "unchanged"
    assert task["evidence"]["before"] == task["evidence"]["after"] == {"climate.rear": 26}


def test_out_of_range_temperature_offers_limit_without_writing(client):
    task = send(client, "空调调到 35 度")["tasks"][0]
    assert task["status"] == "needs_clarification"
    assert task["data"]["suggested_temperature"] == 32
    assert client.get("/api/v2/state").json()["vehicle"]["climate"]["driver"] == 26


def test_mixed_lookup_uses_cloud_and_persists_both_results(client, monkeypatch):
    send(client, "导航去武汉园博园")
    from test_v2_fallback import cloud_response

    calls = cloud_response(monkeypatch, [
        {"clause_id": 2, "intent": "nav.search_along_route", "params": {"keyword": "咖啡店"}},
    ])
    record = send(client, "后排空调调到24度，顺路找家咖啡店", role="rear_passenger")
    climate, lookup = record["tasks"]
    assert climate["evidence_status"] == "verified"
    assert lookup["status"] == "success"
    assert record["route"] == "hybrid"
    assert [event["route"] for event in record["trace"]] == ["edge_fast_path", "cloud"]
    assert json.loads(calls[0][1]["content"])["unresolved"] == [
        {"clause_id": 2, "text": "顺路找家咖啡店"},
    ]
    assert [event["duration_ms"] for event in record["trace"]] == [task["duration_ms"] for task in record["tasks"]]
    state = client.get("/api/v2/state").raise_for_status().json()
    assert state["vehicle"]["climate"]["rear"] == 24
    assert state["navigation"]["candidates"]["id"] == record["cards"][0]["navigation"]["candidates"]["id"]


def test_network_off_skips_cloud_for_independent_lookup(client, monkeypatch):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(model_client, "get_model_client", lambda: pytest.fail("offline"))
    run = send(client, "顺路找家咖啡店", network_off=True)
    assert run["tasks"][0]["error_code"] == "network_unavailable"
    assert run["tasks"][0]["route"] == "local_simulation"
