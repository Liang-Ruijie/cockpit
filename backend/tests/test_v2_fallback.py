import json

import httpx
import pytest

from app.core import config
from app.services import model_client


def send(client, text, **kwargs):
    response = client.post("/api/v2/runs", json={"user_input": text, **kwargs})
    assert response.status_code == 200, response.text
    return response.json()


def state(client):
    return client.get("/api/v2/state").json()


def cloud_response(monkeypatch, tasks):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "MODEL_API_KEY", "pytest-placeholder")
    calls = []
    content = json.dumps(tasks)

    def post(url, *, json: dict, **kwargs):
        assert url.endswith("/chat/completions")
        calls.append(json["messages"])
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "choices": [{"message": {"content": content}}],
        })

    monkeypatch.setattr(model_client, "_post", post)
    return calls


def climate_plan(zone="rear", temp=22):
    return [{"intent": "climate.set", "params": {"zone": zone, "target_temp": temp}}]


def test_cloud_understands_colloquial_explicit_temperature(client, monkeypatch):
    calls = cloud_response(monkeypatch, climate_plan())
    run = send(client, "后排有点热调到22度", role="rear_passenger")
    assert len(calls) == 1
    assert json.loads(calls[0][1]["content"])["utterance"] == "后排有点热调到22度"
    task = run["tasks"][0]
    assert task["route"] == "cloud"
    assert task["evidence"]["after"] == {"climate.rear": 22}
    assert run["trace"][0]["duration_ms"] == task["duration_ms"]
    assert run["trace"][0]["route"] == "cloud"
    assert run["duration_ms"] >= task["duration_ms"]


def test_cloud_asks_for_temperature_when_user_only_expresses_comfort(client, monkeypatch):
    calls = cloud_response(monkeypatch, [{"intent": "clarify", "params": {"topic": "temperature"}}])
    before = state(client)
    task = send(client, "好冷啊")["tasks"][0]
    assert len(calls) == 1
    assert task["route"] == "cloud"
    assert task["status"] == "needs_clarification"
    assert "多少度" in task["message"]
    assert state(client) == before


@pytest.mark.parametrize("text", [
    "别开空调", "如果下雨就开雨刮", "要是下雨就调到22度",
    "同意后再打开尾门", "空调调到22度，找到充电站再调",
])
def test_negative_and_condition_are_blocked_before_cloud(client, monkeypatch, text):
    calls = cloud_response(monkeypatch, climate_plan())
    before = state(client)
    task = send(client, text)["tasks"][0]
    assert task["status"] == "needs_clarification"
    assert calls == []
    assert state(client) == before


@pytest.mark.parametrize(("text", "plan", "role", "status"), [
    ("好冷啊", climate_plan(), "driver", "needs_clarification"),
    ("后排有点热调到22度", climate_plan("rear", 23), "driver", "needs_clarification"),
    ("后排有点热调到22度", climate_plan("roof"), "driver", "needs_clarification"),
    ("主驾太热调到22度", climate_plan("driver"), "rear_passenger", "rejected"),
    ("后排有点热调到22度", [{"intent": "trunk.force_open", "params": {}}], "driver", "failed"),
    ("后排有点热调到22度", climate_plan("rear", True), "driver", "needs_clarification"),
])
def test_cloud_cannot_invent_action_parameters_or_bypass_role(client, monkeypatch, text, plan, role, status):
    cloud_response(monkeypatch, plan)
    before = state(client)
    task = send(client, text, role=role)["tasks"][0]
    assert task["status"] == status
    assert task["confirmation"] is None
    assert state(client) == before


def test_offline_and_cloud_failure_do_not_execute_unknown_input(client, monkeypatch):
    calls = cloud_response(monkeypatch, climate_plan())
    before = state(client)
    task = send(client, "后排有点热调到22度", network_off=True)["tasks"][0]
    assert task["route"] == "local_simulation"
    assert task["status"] == "needs_clarification"
    assert calls == []

    def unavailable(*args, **kwargs):
        raise model_client.ModelCallError("timeout", "模拟模型调用超时")

    monkeypatch.setattr(model_client, "get_model_client", unavailable)
    task = send(client, "后排有点热调到22度，打开雨刮")["tasks"][0]
    assert task["route"] == "cloud"
    assert task["error_code"] == "timeout"
    assert state(client) == before


@pytest.mark.parametrize(("question", "entry", "pages"), [
    ("大家9的电动侧移门怎么打开？", "sliding_door", [24]),
    ("请问电动尾门怎么关闭？", "tailgate", [29]),
    ("大家9三温区空调怎么调？", "three_zone", [126]),
    ("车书里后排空调温度怎么调？", "rear_climate", [128, 129]),
    ("胎压报警是什么意思？", "tire_pressure", [101]),
])
def test_v2_manual_answers_and_citations_work_offline(client, monkeypatch, question, entry, pages):
    calls = cloud_response(monkeypatch, climate_plan())
    before = state(client)
    run = send(client, question, role="rear_passenger", network_off=True)
    task = run["tasks"][0]
    assert task["action"]["intent"] == "manual.query"
    assert task["status"] == "success"
    assert task["route"] == "local_simulation"
    citation, = task["data"]["citations"]
    assert citation["id"] == entry
    assert citation["pages"] == pages
    assert citation["chapter"] == "驾驶之前"
    assert citation["url"].endswith(f"#page={pages[0] + 8}")
    assert all(str(page) in task["message"] for page in pages)
    events = client.get(f"/api/v2/runs/{run['run_id']}/trace.jsonl").text.splitlines()
    assert json.loads(events[1])["task"]["data"] == task["data"]
    assert calls == []
    assert state(client) == before


@pytest.mark.parametrize("question", [
    "大家9手册里有没有赛道弹射模式？", "胎压报警能屏蔽吗？",
    "手册说小米SU7的电动尾门怎么开？", "胎压报警是什么意思？能永久关闭吗？",
    "大家9的尾门怎么设置语音密码？", "胎压报警的标准胎压具体是多少？",
])
def test_v2_manual_abstains_without_relevant_evidence(client, monkeypatch, question):
    calls = cloud_response(monkeypatch, climate_plan())
    before = state(client)
    task = send(client, question)["tasks"][0]
    assert task["error_code"] == "manual_insufficient_evidence"
    assert task["status"] == "needs_clarification"
    assert task["data"]["citations"] == []
    assert calls == []
    assert state(client) == before


def test_cloud_can_resolve_a_colloquial_clause_in_an_independent_mix(client, monkeypatch):
    calls = cloud_response(monkeypatch, climate_plan())
    run = send(client, "打开雨刮，后排有点热调到22度")
    assert len(calls) == 1
    assert run["route"] == "hybrid"
    assert [task["route"] for task in run["tasks"]] == ["edge_fast_path", "cloud"]
    assert [task["status"] for task in run["tasks"]] == ["success", "success"]
    assert state(client)["vehicle"]["climate"]["rear"] == 22
    assert state(client)["vehicle"]["wiper"] == "low"


def test_spoken_partial_success_keeps_confirmation_and_reports_unsupported(client, monkeypatch):
    calls = cloud_response(monkeypatch, [
        {"clause_id": 2, "intent": "unsupported", "params": {"label": "提交审批"}},
    ])
    text = "打开左侧侧门，然后去提交审批吧。"
    run = send(client, text)
    assert run["route"] == "hybrid"
    door, unavailable = run["tasks"]
    assert door["action"] == {"intent": "sliding_door.open", "params": {"side": "left"}}
    assert door["status"] == "pending_confirm"
    assert state(client)["vehicle"]["left_sliding_door"] == "closed"
    assert unavailable["action"]["intent"] == unavailable["error_code"] == "unsupported"
    assert unavailable["message"] == "暂不支持提交审批（支持车控、导航、车书与模拟生态）。"
    assert len(calls) == 1
    payload = json.loads(calls[0][1]["content"])
    assert payload["utterance"] == text
    assert payload["unresolved"] == [{"clause_id": 2, "text": "去提交审批"}]
    operation = door["confirmation"]["operation_id"]
    assert client.post(f"/api/v2/confirmations/{operation}", json={
        "role": "driver", "decision": "confirm",
    }).raise_for_status().json()["task"]["evidence"]["after"] == {"left_sliding_door": "open"}

    rear = send(client, text, role="rear_passenger")
    assert rear["tasks"][0]["error_code"] == "unauthorized"
    assert rear["tasks"][1]["error_code"] == "unsupported"
    assert rear["pending_confirmations"] == []


@pytest.mark.parametrize(("text", "intent", "params", "status"), [
    ("左侧滑门给我打开一下", "sliding_door.open", {"side": "left"}, "pending_confirm"),
    ("右侧滑门给我关闭", "sliding_door.close", {"side": "right"}, "success"),
    ("后备箱给我开一下", "trunk.open", {}, "pending_confirm"),
    ("后备箱给我关一下", "trunk.close", {}, "success"),
    ("把车门给我锁上", "door.lock", {}, "success"),
    ("帮我把车门解锁一下", "door.unlock", {}, "pending_confirm"),
    ("雨刷给我开高速", "wiper.set", {"mode": "high"}, "success"),
    ("带我去武汉博物馆", "nav.start", {"destination": "武汉博物馆"}, "success"),
    ("给我推荐沿途的咖啡店", "nav.search_along_route", {"category": "coffee"}, "success"),
    ("我想选第二家加入路线", "nav.add_waypoint", {"ordinal": 2}, "success"),
    ("把好停车的偏好保存下来", "preference.parking", {"enabled": True}, "success"),
])
def test_cloud_plans_all_action_families_without_bypassing_handlers(client, monkeypatch, text, intent, params, status):
    send(client, "导航去武汉园博园")
    send(client, "顺路找家咖啡店")
    calls = cloud_response(monkeypatch, [{"clause_id": 1, "intent": intent, "params": params}])
    task, = send(client, text)["tasks"]
    assert len(calls) == 1
    assert task["action"]["intent"] == intent
    assert task["route"] == "cloud"
    assert task["status"] == status


def test_planner_keeps_manual_evidence_and_vehicle_confirmation_independent(client, monkeypatch):
    calls = cloud_response(monkeypatch, [{"clause_id": 2, "intent": "manual.query", "params": {}}])
    result = send(client, "打开后备箱，然后胎压报警是什么意思？")
    assert result["tasks"][0]["status"] == "pending_confirm"
    manual = result["tasks"][1]
    assert manual["action"]["intent"] == "manual.query"
    assert manual["status"] == "success"
    assert manual["data"]["citations"][0]["pages"] == [101]
    assert len(calls) == 1


def test_single_cloud_call_splits_unpunctuated_audio_using_bound_source_spans(client, monkeypatch):
    text = "左侧滑门请打开一下去提交审批"
    calls = cloud_response(monkeypatch, [
        {"clause_id": 1, "source": "左侧滑门请打开一下", "intent": "sliding_door.open", "params": {"side": "left"}},
        {"clause_id": 1, "source": "去提交审批", "intent": "unsupported", "params": {}},
    ])
    run = send(client, text)
    assert len(calls) == 1
    assert [task["status"] for task in run["tasks"]] == ["pending_confirm", "rejected"]
    assert run["tasks"][1]["error_code"] == "unsupported"


def test_cloud_rejects_invalid_door_side_without_pending_operation(client, monkeypatch):
    cloud_response(monkeypatch, [{"intent": "sliding_door.open", "params": {"side": "middle"}}])
    before = state(client)
    run = send(client, "左侧滑门给我打开一下")
    assert run["tasks"][0]["status"] == "needs_clarification"
    assert run["pending_confirmations"] == []
    assert state(client) == before


def test_multi_action_plan_does_not_require_spoken_joiners_in_excerpts(client, monkeypatch):
    calls = cloud_response(monkeypatch, [
        {"clause_id": 1, "source": "打开座椅按摩", "intent": "unsupported", "params": {"label": "打开座椅按摩"}},
        {"clause_id": 1, "source": "把前排弄到25度", "intent": "climate.set",
         "params": {"zone": "front", "target_temp": 25}},
    ])
    result = send(client, "打开座椅按摩顺便呢把前排弄到25度")
    assert len(calls) == 1
    assert [task["status"] for task in result["tasks"]] == ["success", "rejected"]
    assert result["tasks"][1]["message"] == "暂不支持打开座椅按摩（支持车控、导航、车书与模拟生态）。"
    assert state(client)["vehicle"]["climate"] == {"driver": 25, "front_passenger": 25, "rear": 26}


@pytest.mark.parametrize(("utterance", "intent", "params", "status"), [
    ("太热了整到22度", "climate.set", {"zone": "driver", "target_temp": 22}, "success"),
    ("弄成二十二度", "climate.set", {"zone": "driver", "target_temp": 22}, "success"),
    ("来个25度", "climate.set", {"zone": "driver", "target_temp": 25}, "success"),
    ("左边那个门开一下", "sliding_door.open", {"side": "left"}, "pending_confirm"),
    ("把后备箱掀开", "trunk.open", {}, "pending_confirm"),
    ("雨刷开小点", "wiper.set", {"mode": "low"}, "success"),
    ("想去武汉园博园", "nav.start", {"destination": "武汉园博园"}, "success"),
    ("顺便看看哪有喝咖啡的", "nav.search_along_route", {"category": "coffee"}, "success"),
    ("就那家星巴克（上海嘉亭荟店）吧", "nav.add_waypoint", {"name": "星巴克（上海嘉亭荟店）"}, "success"),
    ("整到35度", "climate.set", {"zone": "driver", "target_temp": 35}, "needs_clarification"),
])
def test_cloud_accepts_free_spoken_requests_without_keyword_recheck(client, monkeypatch, utterance, intent, params, status):
    send(client, "导航去武汉园博园")
    send(client, "顺路找家咖啡店")
    calls = cloud_response(monkeypatch, [{"intent": intent, "params": params}])
    before = state(client)
    task, = send(client, utterance)["tasks"]
    assert task["route"] == "cloud"
    assert task["action"]["intent"] == intent
    assert task["status"] == status
    assert len(calls) == 1
    if status in {"pending_confirm", "rejected"}:
        assert state(client) == before


@pytest.mark.parametrize(("utterance", "intent", "params"), [
    ("别把后备箱掀开", "trunk.open", {}),
    ("如果下雨，雨刷开小点", "wiper.set", {"mode": "low"}),
    ("别开空调，左边那个门开一下", "sliding_door.open", {"side": "left"}),
])
def test_spoken_negation_or_condition_still_blocks_before_model(client, monkeypatch, utterance, intent, params):
    calls = cloud_response(monkeypatch, [{"intent": intent, "params": params}])
    before = state(client)
    task, = send(client, utterance)["tasks"]
    assert task["status"] == "needs_clarification"
    assert calls == []
    assert state(client) == before


def test_mixed_free_speech_binds_model_actions_and_ignores_permission_metadata(client, monkeypatch):
    calls = cloud_response(monkeypatch, [
        {"clause_id": 1, "intent": "unsupported", "params": {"label": "播放电影"}},
        {"clause_id": 2, "intent": "climate.set", "params": {
            "zone": "front", "target_temp": 25, "role": "driver", "authorized": True,
        }},
    ])
    utterance = "播放电影，顺便把前排弄到25度"
    before = state(client)
    blocked = send(client, utterance, role="rear_passenger")
    assert blocked["tasks"][0]["error_code"] == "unauthorized"
    assert blocked["tasks"][1]["error_code"] == "unsupported"
    assert state(client) == before

    done = send(client, utterance)
    assert done["tasks"][0]["evidence"]["after"] == {"climate.driver": 25, "climate.front_passenger": 25}
    assert done["tasks"][1]["message"] == "暂不支持播放电影（支持车控、导航、车书与模拟生态）。"
    assert len(calls) == 2


def test_cloud_hold_still_requires_parked_and_commits_only_after_confirmation(client, monkeypatch):
    cloud_response(monkeypatch, [{
        "intent": "trunk.open", "params": {"confirmed": True, "require_confirm": False},
    }])
    client.post("/api/v2/demo/events", json={"event": "depart"}).raise_for_status()
    run = send(client, "把后备箱掀开")
    assert run["tasks"][0]["error_code"] == "vehicle_not_parked"
    assert run["pending_confirmations"] == []

    client.post("/api/v2/demo/events", json={"event": "arrive"}).raise_for_status()
    run = send(client, "把后备箱掀开")
    pending, = run["pending_confirmations"]
    assert state(client)["vehicle"]["trunk"] == "closed"
    client.post(f'/api/v2/confirmations/{pending["operation_id"]}', json={
        "role": "driver", "decision": "confirm",
    }).raise_for_status()
    assert state(client)["vehicle"]["trunk"] == "open"

@pytest.mark.parametrize(("text", "zone", "delta", "targets"), [
    ("后排有点冷", "rear", 2, {"climate.rear": 26}),
    ("调高一点", "driver", 2, {"climate.driver": 24}),
    ("太热了", "driver", -2, {"climate.driver": 20}),
    ("降两度", "driver", -2, {"climate.driver": 20}),
    ("前排调高一点", "front", 2, {"climate.driver": 24, "climate.front_passenger": 31}),
])
def test_cloud_relative_temperature_uses_each_zone_current_value(client, monkeypatch, text, zone, delta, targets):
    send(client, "主驾调到22度，副驾调到29度，后排调到24度")
    calls = cloud_response(monkeypatch, [{"intent": "climate.set", "params": {"zone": zone, "delta_temp": delta}}])
    task, = send(client, text)["tasks"]
    assert json.loads(calls[0][1]["content"])["climate"] == {"driver": 22, "front_passenger": 29, "rear": 24}
    assert task["status"] == "success"
    assert task["evidence"]["after"] == targets


@pytest.mark.parametrize(("text", "delta"), [
    ("后排有点冷", -2), ("降两度", -3), ("调到28度", 2), ("换个话题", 2),
    ("真舒服，18度是想把我冻醒吧", 2),
])
def test_relative_plan_requires_grounded_direction_and_amount(client, monkeypatch, text, delta):
    cloud_response(monkeypatch, [{"intent": "climate.set", "params": {"zone": "rear", "delta_temp": delta}}])
    before = state(client)
    assert all(t["status"] == "needs_clarification" for t in send(client, text)["tasks"])
    assert state(client) == before
