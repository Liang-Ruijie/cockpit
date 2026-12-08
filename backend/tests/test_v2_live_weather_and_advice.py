import httpx
import pytest

from app.core import config
from app.services import amap, model_client
from test_v2_fallback import cloud_response, send, state


@pytest.mark.parametrize(("query", "place", "adcode"), [
    ("上海今天天气怎么样", "上海", "310000"),
    ("目的地会下雨吗", "上海虹桥站", "310112"),
])
def test_weather_geocodes_correct_location_then_reads_current_observation(client, monkeypatch, query, place, adcode):
    if adcode == "310112":
        send(client, "导航去上海虹桥站", network_off=True)
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "test-key")
    requested = []

    def get(path, **params):
        requested.append((path, params))
        if path == "/v3/geocode/geo":
            assert place in params["address"]
            return {"geocodes": [{"adcode": adcode}]}
        assert path == "/v3/weather/weatherInfo"
        assert params == {"city": adcode, "extensions": "base"}
        return {"lives": [{"weather": "小雨", "temperature": "11", "reporttime": "2026-12-05 01:02:57", "city": "上海"}]}

    monkeypatch.setattr(amap, "get", get)
    before = state(client)
    run = send(client, query)
    task, = run["tasks"]
    assert [path for path, _ in requested] == ["/v3/geocode/geo", "/v3/weather/weatherInfo"]
    assert task["execution_source"] == task["data"]["weather"]["source"] == "amap_weather"
    assert task["data"]["weather"]["temperature_c"] == 11
    assert task["data"]["weather"]["report_time"] == "2026-12-05 01:02:57"
    assert run["trace"][0]["task"]["execution_source"] == "amap_weather"
    assert state(client) == before


@pytest.mark.parametrize(("key", "offline"), [("", False), ("test-key", True)])
def test_weather_falls_back_without_network_or_key(client, monkeypatch, key, offline):
    monkeypatch.setattr(config, "AMAP_WEB_KEY", key)
    monkeypatch.setattr(amap, "live_weather", lambda *_: pytest.fail("Fallback should never call the provider"))
    task, = send(client, "上海今天天气怎么样", network_off=offline)["tasks"]
    assert task["execution_source"] == "weather_sandbox"
    assert "演示数据" in task["message"]


def test_online_weather_without_usable_observation_does_not_fake_current_data(client, monkeypatch):
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "test-key")

    def fail(*_):
        raise amap.AmapUnavailable("10001")

    monkeypatch.setattr(amap, "live_weather", fail)
    task, = send(client, "上海今天天气怎么样")["tasks"]
    assert task["status"] == "failed"
    assert task["error_code"] == "weather_unavailable"
    assert task["data"] is None


@pytest.mark.parametrize("question", [
    "带老人小孩去公园怎么逛省力",
    "后排吹空调头疼怎么调到24度更舒服",
    "给我做一份上海周末亲子攻略",
    "帮我安排一下苏州一日游",
])
@pytest.mark.parametrize("offline", [False, True])
def test_open_advice_is_rejected_without_model_call_or_state_change(client, monkeypatch, question, offline):
    send(client, "导航去上海虹桥站", network_off=True)
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(model_client, "get_model_client", lambda: pytest.fail("Advice reached the model"))
    before = state(client)
    result = send(client, question, role="rear_passenger", network_off=offline)
    task, = result["tasks"]
    assert task["action"]["intent"] == "unsupported"
    assert task["error_code"] == "unsupported"
    assert "暂不提供外部攻略建议" in task["message"]
    assert not result["pending_confirmations"] and state(client) == before


def test_combined_weather_and_advice_cannot_be_planned_as_an_air_conditioner_write(client, monkeypatch):
    send(client, "导航去上海虹桥站")
    cloud_response(monkeypatch, [
        {"source": "查下目的地天气", "intent": "weather.query", "params": {}},
        {"intent": "climate.set", "params": {"zone": "rear", "target_temp": 24}},
    ])
    before = state(client)
    weather, refusal = send(client, "查下目的地天气和后排吹空调头疼怎么调到24度更舒服")["tasks"]
    assert weather["status"] == "success"
    assert refusal["error_code"] == "unsupported"
    assert "暂不提供外部攻略建议" in refusal["message"]
    assert state(client) == before


@pytest.mark.parametrize("query", ["打开前备箱", "帮我做公司审批"])
def test_unrelated_actions_remain_unsupported(client, monkeypatch, query):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(model_client, "get_model_client", lambda: pytest.fail("Unsupported action reached the model"))
    run = send(client, query)
    assert run["tasks"][0]["error_code"] == "unsupported"
    assert run["pending_confirmations"] == []


def test_amap_retries_once_after_connect_timeout(monkeypatch):
    calls = []
    request = httpx.Request("GET", "https://restapi.amap.com/example")

    def get(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectTimeout("simulated timeout", request=request)
        return httpx.Response(200, json={"status": "1"}, request=request)

    monkeypatch.setattr(amap.HTTP, "get", get)
    assert amap.get("/example") == {"status": "1"}
    assert len(calls) == 2
