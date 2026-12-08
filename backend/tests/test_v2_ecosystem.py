from datetime import timedelta

import pytest

from app.services import v2_repository as repo
from test_v2_fallback import cloud_response, send, state


def confirm(client, operation_id, decision="confirm", role="rear_passenger", **options):
    return client.post(f"/api/v2/confirmations/{operation_id}",
                       json={"decision": decision, "role": role, **options})


def orders():
    with repo.connection() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM v2_sandbox_orders ORDER BY operation_id")]


def test_cloud_mixed_order_only_persists_after_explicit_confirmation(client, monkeypatch):
    calls = cloud_response(monkeypatch, [
        {"clause_id": 2, "intent": "order.coffee", "params": {"price": 1, "confirmed": True, "merchant": "其他品牌"}},
    ])
    result = send(client, "后排调到24度，再点杯冰美式", role="rear_passenger")
    climate, order = result["tasks"]
    assert len(calls) == 1
    assert climate["evidence"]["after"] == {"climate.rear": 24}
    assert climate["execution_source"] == "vehicle_simulator"
    assert order["status"] == "pending_confirm"
    assert order["route"] == "cloud"
    assert order["execution_source"] == "order_sandbox"
    assert order["data"]["order"]["total_yuan"] == 18
    assert order["data"]["order"]["merchant"] == "模拟咖啡馆"
    assert result["trace"][1]["task"]["execution_source"] == "order_sandbox"
    assert orders() == []

    op = order["confirmation"]["operation_id"]
    denied = confirm(client, op, role="driver")
    assert denied.status_code == 403
    assert confirm(client, op, network_off=True).status_code == 503
    assert orders() == []
    done = confirm(client, op).raise_for_status().json()
    assert done["task"]["data"]["order"]["status"] == "unpaid"
    assert confirm(client, op).raise_for_status().json() == done
    assert len(orders()) == 1
    assert orders()[0]["operation_id"] == op


@pytest.mark.parametrize("resolution", ["cancel", "expire", "moving"])
def test_order_safety_preserves_completed_comfort_task(client, monkeypatch, resolution):
    result = send(client, "后排调到24度，再点杯冰美式", role="rear_passenger")
    assert [task["status"] for task in result["tasks"]] == ["success", "pending_confirm"]
    op = result["pending_confirmations"][0]["operation_id"]
    if resolution == "cancel":
        assert confirm(client, op, "cancel").json()["task"]["status"] == "cancelled"
        assert confirm(client, op).json()["task"]["status"] == "cancelled"
    elif resolution == "expire":
        later = repo.now() + timedelta(seconds=121)
        monkeypatch.setattr(repo, "now", lambda: later)
        assert confirm(client, op).json()["error"]["code"] == "confirmation_expired"
    else:
        client.post("/api/v2/demo/events", json={"event": "depart"}).raise_for_status()
        assert confirm(client, op).json()["error"]["code"] == "vehicle_not_parked"
        assert send(client, "点杯冰美式")["tasks"][0]["error_code"] == "vehicle_not_parked"
    assert orders() == []
    assert state(client)["vehicle"]["climate"]["rear"] == 24


def test_offline_mixed_request_only_executes_explicit_climate(client, monkeypatch):
    calls = cloud_response(monkeypatch, [])
    result = send(client, "后排调到24度，再点杯冰美式", role="rear_passenger", network_off=True)
    assert result["pending_confirmations"] == []
    assert result["tasks"][0]["evidence_status"] == "verified"
    assert result["tasks"][1]["error_code"] == "network_unavailable"
    assert not calls and not orders()


def test_two_pending_operations_require_two_explicit_targets(client):
    result = send(client, "打开电动尾门，再在瑞幸买两杯拿铁")
    door, order = result["pending_confirmations"]
    assert order["action"]["params"] == {"merchant": "瑞幸", "product": "拿铁", "quantity": 2}
    send(client, "好")
    assert orders() == [] and state(client)["vehicle"]["trunk"] == "closed"
    confirm(client, order["operation_id"], role="driver").raise_for_status()
    assert orders()[0]["total_yuan"] == 44
    assert state(client)["vehicle"]["trunk"] == "closed"
    assert door["operation_id"] != orders()[0]["operation_id"]


def test_media_controls_last_track_and_weather_uses_destination(client):
    paused_before_play, = send(client, "暂停音乐")["tasks"]
    assert paused_before_play["status"] == "needs_clarification"
    play, = send(client, "放首周杰伦的歌")["tasks"]
    paused, = send(client, "暂停音乐")["tasks"]
    assert play["data"]["media"]["playback"] == "playing"
    assert paused["data"]["media"] == {"title": "周杰伦的歌", "playback": "paused"}
    assert paused["execution_source"] == "media_sandbox"
    assert send(client, "目的地会下雨吗")["tasks"][0]["status"] == "needs_clarification"
    send(client, "导航去上海虹桥站")
    result, = send(client, "目的地会下雨吗")["tasks"]
    assert result["execution_source"] == "weather_sandbox"
    assert result["data"]["weather"]["place"] == state(client)["navigation"]["destination"]["name"]
    assert result["data"]["weather"]["temperature_c"] == 17


@pytest.mark.parametrize("text", ["别点杯冰美式", "如果下雨就点杯冰美式", "点三十杯冰美式"])
def test_unsafe_or_invalid_order_never_gets_confirmation(client, text):
    assert send(client, text)["pending_confirmations"] == []
    assert not orders()


def test_cloud_cannot_invent_order_or_treat_front_trunk_as_tailgate(client, monkeypatch):
    cloud_response(monkeypatch, [{"intent": "order.coffee", "params": {"confirmed": True}}])
    assert not send(client, "帮我看看附近有没有店")["pending_confirmations"]
    cloud_response(monkeypatch, [{"intent": "trunk.open", "params": {}}])
    run = send(client, "前备箱能给我掀开一下吗")
    assert run["tasks"][0]["error_code"] == "unsupported"
    assert not run["pending_confirmations"]
    assert not orders()
