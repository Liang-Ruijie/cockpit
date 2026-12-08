import json

import pytest

from app.core import config
from app.schemas.v2 import Point
from app.services import amap, model_client
from test_v2_fallback import cloud_response, send, state


@pytest.mark.parametrize(("utterance", "intent", "planned", "clean", "outcome"), [
    ("导航去那个玉田大厦", "nav.start", {"destination": "于田大厦"}, {"destination": "于田大厦"}, "success"),
    ("导航去光谷广场", "nav.start", {"destination": "光谷广场"}, {"destination": "光谷广场"}, "failed"),
    ("顺路找那个螺蛳粉店", "nav.search_along_route", {"keyword": "螺蛳粉"}, {"keyword": "螺蛳粉"}, "success"),
    ("把那个嘉亭荟的星巴克加到路线", "nav.add_waypoint",
     {"name": "星巴克（上海嘉亭荟店）"}, {"name": "星巴克（上海嘉亭荟店）"}, "success"),
    ("放首那个周杰伦的稻香", "media.play", {"query": "周杰伦的稻香"}, {"query": "周杰伦的稻香"}, "success"),
    ("放首那个稻乡", "media.play", {"query": "稻香"}, {"query": "稻香"}, "success"),
    ("查下那个虹桥站的天气", "weather.query", {"place": "上海虹桥站"}, {"place": "上海虹桥站"}, "success"),
    ("上海今天天气怎么样", "weather.query", {"place": "上海"}, {"place": "上海"}, "success"),
    ("帮我点杯那个瑞星冰美式", "order.coffee", {"merchant": "瑞幸", "confirmed": True},
     {"merchant": "瑞幸", "product": "冰美式", "quantity": 1}, "pending_confirm"),
])
def test_open_parameters_are_resolved_by_planner_through_runs_api(
    client, monkeypatch, utterance, intent, planned, clean, outcome,
):
    send(client, "导航去武汉园博园")
    send(client, "顺路找家咖啡店")
    calls = cloud_response(monkeypatch, [{"clause_id": 1, "intent": intent, "params": planned}])

    record = send(client, utterance)
    [task] = record["tasks"]
    [messages] = calls
    assert json.loads(messages[1]["content"])["utterance"] == utterance
    payload = json.loads(messages[1]["content"])
    assert len(payload["unresolved"]) == 1
    if intent == "nav.add_waypoint":
        assert clean["name"] in payload["route_candidates"]
    assert task["route"] == "cloud"
    assert task["action"]["intent"] == intent
    assert clean.items() <= task["action"]["params"].items()
    assert task["status"] == outcome
    if outcome == "failed":
        assert task["error_code"] == "demo_destination_only"
        assert state(client)["navigation"]["destination"]["name"] == "武汉园博园"
    assert len(record["pending_confirmations"]) == (outcome == "pending_confirm")


def test_online_closed_route_whitelist_and_exact_ordinal_do_not_call_model(client, monkeypatch):
    send(client, "导航去武汉园博园")
    send(client, "顺路找家咖啡店")
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(model_client, "get_model_client", lambda: pytest.fail("Closed instruction reached the planner"))
    assert send(client, "选第2家加为途经点")["tasks"][0]["route"] == "edge_fast_path"
    assert send(client, "导航去于田大厦")["tasks"][0]["route"] == "edge_fast_path"


@pytest.mark.parametrize(("utterance", "intent", "param", "value"), [
    ("咱们导航去那个玉田大厦", "nav.start", "destination", "于田大厦"),
    ("顺路帮我找一下那个螺蛳粉", "nav.search_along_route", "keyword", "螺蛳粉"),
    ("放首那个周杰伦的稻香", "media.play", "query", "周杰伦的稻香"),
    ("帮我点杯那个瑞星冰美式", "order.coffee", "merchant", "瑞幸"),
    ("查下那个虹桥站的天气", "weather.query", "place", "上海虹桥站"),
])
def test_mock_uses_same_spoken_parameter_cleanup(client, monkeypatch, utterance, intent, param, value):
    send(client, "导航去武汉园博园")
    monkeypatch.setattr(model_client, "get_model_client", lambda: pytest.fail("Mock reached the planner"))
    [task] = send(client, utterance)["tasks"]
    assert task["route"] == "local_simulation"
    assert task["action"]["intent"] == intent
    assert task["action"]["params"][param] == value


def test_offline_cloud_mode_uses_clean_local_route_and_weather_without_providers(client, monkeypatch):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "test-key")
    monkeypatch.setattr(model_client, "get_model_client", lambda: pytest.fail("Offline reached the planner"))
    monkeypatch.setattr(amap, "get", lambda *_args, **_kwargs: pytest.fail("Offline reached Amap"))
    route = send(client, "导航去那个玉田大厦", network_off=True)["tasks"][0]
    weather = send(client, "查下那个虹桥站的天气", network_off=True)["tasks"][0]
    blocked = send(client, "帮我点杯那个瑞星冰美式", network_off=True)["tasks"][0]
    assert route["status"] == "success"
    assert state(client)["navigation"]["destination"]["name"] == "于田大厦"
    assert weather["data"]["weather"]["place"] == "上海虹桥站"
    assert weather["execution_source"] == "weather_sandbox"
    assert blocked["error_code"] == "network_unavailable"
    assert not blocked["confirmation"]


@pytest.mark.parametrize("utterance", ["回家", "去公司", "导航回家", "导航去我家"])
@pytest.mark.parametrize("offline", [False, True])
def test_unbound_addresses_require_clarification_without_calling_providers(client, monkeypatch, utterance, offline):
    send(client, "导航去上海虹桥站")
    before = state(client)
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "test-key")
    monkeypatch.setattr(model_client, "get_model_client", lambda: pytest.fail("Unbound address reached the planner"))
    monkeypatch.setattr(amap, "get", lambda *_args, **_kwargs: pytest.fail("Unbound address reached Amap"))
    [task] = send(client, utterance, network_off=offline)["tasks"]
    assert task["action"]["intent"] == "clarify"
    assert task["message"] == "要导航到哪个地址？"
    assert state(client) == before


@pytest.mark.parametrize("utterance", ["回家，我家在徐汇公园附近", "回家我家在徐汇公园附近",
                                      "去公司，公司在徐汇公园附近"])
def test_personal_address_with_explicit_location_uses_amap(client, monkeypatch, utterance):
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "test-key")
    requested = []

    def geocode(name):
        requested.append(name)
        coords = (121.17, 31.28) if "于田" in name else (121.44, 31.2)
        return Point(id=name, name=name, location=coords)

    monkeypatch.setattr(amap, "geocode", geocode)
    monkeypatch.setattr(amap, "drive", lambda origin, target: amap.Drive(30000, 1800, [origin, target], []))
    [task] = send(client, utterance)["tasks"]
    assert "徐汇公园附近" in requested
    assert task["status"] == "success"
    assert task["data"]["navigation"]["source"] == "amap"
    assert task["data"]["navigation"]["destination"]["name"] == "徐汇公园附近"


def test_cloud_plan_cannot_send_a_generic_company_name_to_navigation(client, monkeypatch):
    before = state(client)
    cloud_response(monkeypatch, [{"intent": "nav.start", "params": {"destination": "公司"}}])
    [task] = send(client, "下班前把路线安排一下")["tasks"]
    assert task["message"] == "要导航到哪个地址？"
    assert state(client) == before
