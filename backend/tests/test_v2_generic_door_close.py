import pytest

from app.core import config
from app.services import model_client
from test_v2_fallback import cloud_response, send, state


def confirm_vehicle_command(client, text):
    [pending] = send(client, text)["pending_confirmations"]
    client.post(f"/api/v2/confirmations/{pending['operation_id']}", json={
        "decision": "confirm", "role": "driver",
    }).raise_for_status()


def open_electric_doors(client):
    for text in ("打开左侧移门", "打开右侧移门", "打开电动尾门"):
        confirm_vehicle_command(client, text)


@pytest.mark.parametrize(("text", "scope"), [
    ("关闭车门", "sliding"),
    ("把门关上", "sliding"),
    ("我想让你把门关上", "sliding"),
    ("关上所有门", "all"),
])
@pytest.mark.parametrize("network_off", [False, True])
def test_generic_door_command_closes_only_in_scope_and_reads_back(client, monkeypatch, text, scope, network_off):
    open_electric_doors(client)
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(model_client, "get_model_client", lambda: pytest.fail("Determinate closure called the Planner"))
    before = state(client)
    run = send(client, text, network_off=network_off)
    [task] = run["tasks"]
    targets = {"left_sliding_door": "closed", "right_sliding_door": "closed"}
    if scope == "all":
        targets["trunk"] = "closed"

    assert task["action"] == {"intent": "door.close", "params": {"scope": scope}}
    assert task["status"] == "success"
    assert task["evidence_status"] == "verified"
    assert task["evidence"]["before"] == dict.fromkeys(targets, "open")
    assert task["evidence"]["after"] == targets
    assert state(client)["vehicle"] == before["vehicle"] | targets
    assert run["pending_confirmations"] == []
    assert ("尾门仍开启" in task["message"]) is (scope == "sliding")


@pytest.mark.parametrize("text", ["关闭车门", "把门关上", "关上所有门"])
def test_already_closed_is_reported_without_claiming_a_write(client, text):
    before = state(client)
    [task] = send(client, text)["tasks"]
    assert task["evidence_status"] == "unchanged"
    assert task["message"] == "移门和尾门当前均已关闭。"
    assert state(client) == before


def test_only_tailgate_open_requires_explicit_all_doors(client):
    confirm_vehicle_command(client, "打开电动尾门")
    [generic] = send(client, "把门关上")["tasks"]
    assert generic["evidence_status"] == "unchanged"
    assert generic["message"] == "左右移门当前均已关闭。尾门仍开启。"
    [all_doors] = send(client, "关上所有门")["tasks"]
    assert all_doors["evidence"]["after"] == {"trunk": "closed"}
    assert all_doors["message"] == "已关闭尾门。"


@pytest.mark.parametrize("text", ["打开主驾车门", "打开前车门", "把副驾的门关上"])
def test_manual_front_door_is_rejected_before_cloud(client, monkeypatch, text):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(model_client, "get_model_client", lambda: pytest.fail("Manual front door called the Planner"))
    before = state(client)
    [task] = send(client, text)["tasks"]
    assert task["error_code"] == "unsupported"
    assert task["confirmation"] is None
    assert state(client) == before


@pytest.mark.parametrize(("role", "moving", "code"), [
    ("rear_passenger", False, "unauthorized"),
    ("guest", False, "unauthorized"),
    ("rear_passenger", True, "unauthorized"),
    ("driver", True, "vehicle_not_parked"),
])
def test_generic_door_close_keeps_role_and_parked_checks(client, role, moving, code):
    if moving:
        client.post("/api/v2/demo/events", json={"event": "depart"}).raise_for_status()
    before = state(client)
    [task] = send(client, "关上所有门", role=role)["tasks"]
    assert task["status"] == "rejected"
    assert task["error_code"] == code
    assert state(client) == before


@pytest.mark.parametrize("text", ["别把门关上", "如果下雨就关上所有门", "打开左侧移门，关上所有门"])
def test_generic_action_never_bypasses_safety_or_write_conflict_checks(client, text):
    open_electric_doors(client)
    before = state(client)
    run = send(client, text)
    assert [task["status"] for task in run["tasks"]] == ["needs_clarification"]
    assert run["pending_confirmations"] == []
    assert state(client) == before


def test_generic_closure_satisfies_lock_interlock_for_the_same_turn(client):
    confirm_vehicle_command(client, "解锁车门")
    open_electric_doors(client)
    close, lock = send(client, "关上所有门，然后锁好车门")["tasks"]
    assert close["evidence_status"] == lock["evidence_status"] == "verified"
    assert state(client)["vehicle"]["door_lock"] == "locked"


def test_cloud_cannot_expand_a_generic_request_to_include_the_tailgate(client, monkeypatch):
    open_electric_doors(client)
    calls = cloud_response(monkeypatch, [
        {"intent": "door.close", "source": "把门关上", "params": {"scope": "all"}},
    ])
    [task] = send(client, "好了请把门关上")["tasks"]
    assert len(calls) == 1
    assert task["status"] == "success" and task["route"] == "cloud"
    assert task["action"]["params"] == {"scope": "sliding"}
    assert state(client)["vehicle"]["trunk"] == "open"


def test_cloud_cannot_reinterpret_an_explicit_manual_front_door_as_an_electric_door(client, monkeypatch):
    calls = cloud_response(monkeypatch, [
        {"intent": "sliding_door.open", "params": {"side": "left"}},
    ])
    before = state(client)
    [task] = send(client, "可不可以打开主驾车门")["tasks"]
    assert len(calls) == 1
    assert task["error_code"] == "unsupported"
    assert task["confirmation"] is None
    assert state(client) == before


@pytest.mark.parametrize(("utterance", "source", "expected"), [
    ("你能帮我把门关上吗", "你能帮我把门关上吗", "success"),
    ("门关上了吗", "门关上了吗", "needs_clarification"),
])
def test_cloud_validates_polite_requests_without_acting_on_status_questions(
    client, monkeypatch, utterance, source, expected,
):
    open_electric_doors(client)
    before = state(client)
    cloud_response(monkeypatch, [{"intent": "door.close", "source": source, "params": {"scope": "sliding"}}])
    [task] = send(client, utterance)["tasks"]
    assert task["status"] == expected
    if expected == "success":
        assert task["evidence"]["after"] == {"left_sliding_door": "closed", "right_sliding_door": "closed"}
    else:
        assert state(client) == before
