import pytest

from test_v2_fallback import send, state


def test_temperature_feedback_uses_each_zone_readback_and_reports_unchanged(client):
    lowered, = send(client, "主驾调到22度")["tasks"]
    assert lowered["message"] == "已为您将主驾温度从 26°C 调低至 22°C。"

    combined, = send(client, "前排调到24度")["tasks"]
    assert combined["message"] == (
        "已为您将主驾温度从 22°C 调高至 24°C。已为您将副驾温度从 26°C 调低至 24°C。"
    )
    repeated, = send(client, "前排调到24度")["tasks"]
    assert repeated["evidence_status"] == "unchanged"
    assert repeated["message"] == "主驾温度当前已是 24°C，无需调整。副驾温度当前已是 24°C，无需调整。"

    send(client, "副驾调到25度")
    partial, = send(client, "前排调到24度")["tasks"]
    assert partial["evidence_status"] == "verified"
    assert partial["message"] == (
        "主驾温度当前已是 24°C，无需调整。已为您将副驾温度从 25°C 调低至 24°C。"
    )


def test_wiper_feedback_uses_actual_before_and_after_modes(client):
    first, = send(client, "打开雨刮")["tasks"]
    assert first["message"] == "已将雨刮从关闭调至低速。"
    next_mode, = send(client, "把雨刮调到高速")["tasks"]
    assert next_mode["message"] == "已将雨刮从低速调至高速。"
    repeated, = send(client, "把雨刮调到高速")["tasks"]
    assert repeated["evidence_status"] == "unchanged"
    assert "调至" not in repeated["message"]


@pytest.mark.parametrize(("components", "label"), [
    (("左侧移门",), "左侧移门"),
    (("右侧移门",), "右侧移门"),
    (("尾门",), "尾门"),
    (("左侧移门", "右侧移门", "尾门"), "左侧移门、右侧移门、尾门"),
])
def test_open_body_parts_block_departure_and_lock_until_closed(client, components, label):
    send(client, "导航去武汉园博园")
    send(client, "顺路找家咖啡店")

    for command in ("解锁车门", *(f"打开{part}" for part in components)):
        [pending] = send(client, command)["pending_confirmations"]
        client.post(f"/api/v2/confirmations/{pending['operation_id']}", json={
            "decision": "confirm", "role": "driver",
        }).raise_for_status()
    before = state(client)
    assert before["vehicle"]["motion"] == "parked"
    assert before["vehicle"]["door_lock"] == "unlocked"

    blocked = client.post("/api/v2/demo/events", json={"event": "depart"})
    assert blocked.status_code == 422
    assert blocked.json()["error"] == {
        "code": "body_open",
        "message": f"检测到{label}尚未关闭，请先关闭后再切入 D 挡行驶。",
    }
    rejected, = send(client, "锁好车门")["tasks"]
    assert rejected["status"] == "rejected"
    assert rejected["error_code"] == "body_open"
    assert rejected["message"] == f"请先关闭{label}后再锁车。"
    assert send(client, "锁好车门", role="rear_passenger")["tasks"][0]["error_code"] == "unauthorized"
    assert state(client) == before

    for part in components:
        assert send(client, f"关闭{part}")["tasks"][0]["status"] == "success"
    assert client.post("/api/v2/demo/events", json={"event": "depart"}).raise_for_status().json()["vehicle"]["motion"] == "moving"
    assert send(client, "锁好车门")["tasks"][0]["evidence"]["after"] == {"door_lock": "locked"}
    assert state(client)["navigation"] == before["navigation"]


def test_waypoint_feedback_uses_committed_route_change_and_preserves_destination(client):
    send(client, "导航去武汉园博园")
    candidates = send(client, "顺路找家咖啡店")["cards"][0]["navigation"]["candidates"]
    added, = send(client, "选第2家加为途经点", role="rear_passenger")["tasks"]
    assert added["message"] == (
        f"已将{candidates['items'][1]['name']}加入途经点，预计多绕行 6 分钟，"
        "当前总预计 38 分钟，终点仍是武汉园博园。"
    )
    assert state(client)["navigation"] == added["data"]["navigation"]


def test_departure_locks_closed_doors_and_parking_preserves_the_lock(client):
    def event(name):
        return client.post("/api/v2/demo/events", json={"event": name}).raise_for_status().json()

    def confirm_unlock():
        [pending] = send(client, "解锁车门")["pending_confirmations"]
        client.post(f"/api/v2/confirmations/{pending['operation_id']}", json={
            "decision": "confirm", "role": "driver",
        }).raise_for_status()

    confirm_unlock()
    assert state(client)["vehicle"]["door_lock"] == "unlocked"

    departure = event("depart")
    assert departure["vehicle"]["motion"] == "moving"
    assert departure["vehicle"]["door_lock"] == "locked"
    assert departure["notice"] == "行车自动落锁。"
    assert state(client)["vehicle"] == departure["vehicle"]
    assert event("depart")["notice"] is None

    unlock, = send(client, "解锁车门")["tasks"]
    assert unlock["error_code"] == "vehicle_not_parked"
    assert state(client)["vehicle"]["door_lock"] == "locked"

    assert event("park")["vehicle"]["door_lock"] == "locked"
    confirm_unlock()
    assert state(client)["vehicle"]["door_lock"] == "unlocked"


@pytest.mark.parametrize(("utterance", "target", "label"), [
    ("后排空调调到32度", 32, "32°C"),
    ("后排空调调到LO", 17, "LO"),
    ("后排空调调到HI", 33, "HI"),
])
def test_temperature_range_and_modes_match_handbook(client, utterance, target, label):
    task, = send(client, utterance, role="rear_passenger")["tasks"]
    assert task["status"] == "success"
    assert task["evidence"]["after"] == {"climate.rear": target}
    assert label in task["message"]


def test_open_charge_port_blocks_left_sliding_door_before_and_after_confirmation(client):
    def change_port(event):
        return client.post("/api/v2/demo/events", json={"event": event}).raise_for_status().json()

    [left] = send(client, "打开左侧移门")["pending_confirmations"]
    opened = change_port("open_charge_port")
    assert opened["vehicle"]["charge_port"] == "open"
    blocked, = send(client, "打开左侧移门")["tasks"]
    assert blocked["error_code"] == "charge_port_open"
    assert blocked["confirmation"] is None

    response = client.post(f"/api/v2/confirmations/{left['operation_id']}", json={
        "role": "driver", "decision": "confirm",
    })
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "charge_port_open"
    assert state(client)["vehicle"]["left_sliding_door"] == "closed"
    assert len(send(client, "打开右侧移门")["pending_confirmations"]) == 1
    change_port("close_charge_port")
    assert len(send(client, "打开左侧移门")["pending_confirmations"]) == 1


def test_departure_requires_closed_charge_port_and_preserves_existing_state(client):
    def event(name):
        return client.post("/api/v2/demo/events", json={"event": name})

    send(client, "导航去武汉园博园")
    [pending] = send(client, "解锁车门")["pending_confirmations"]
    client.post(f"/api/v2/confirmations/{pending['operation_id']}", json={
        "decision": "confirm", "role": "driver",
    }).raise_for_status()
    event("open_charge_port").raise_for_status()
    before = state(client)

    blocked = event("depart")
    assert blocked.status_code == 422
    assert blocked.json()["error"] == {
        "code": "body_open",
        "message": "检测到充电口盖尚未关闭，请先关闭后再切入 D 挡行驶。",
    }
    assert state(client) == before

    event("close_charge_port").raise_for_status()
    departed = event("depart").raise_for_status().json()
    assert departed["vehicle"]["motion"] == "moving"
    assert departed["vehicle"]["door_lock"] == "locked"
    assert departed["vehicle"]["charge_port"] == "closed"
    assert departed["navigation"] == before["navigation"]
    for name in ("open_charge_port", "close_charge_port"):
        assert event(name).json()["error"]["code"] == "vehicle_not_parked"
    assert state(client)["vehicle"] == departed["vehicle"]
