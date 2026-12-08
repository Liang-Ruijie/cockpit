from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest

from app.core import db
from app.services import v2_repository as repo


def task(client, text, role="driver"):
    response = client.post("/api/v2/runs", json={"user_input": text, "role": role})
    assert response.status_code == 200, response.text
    run = response.json()
    return run, run["tasks"][0]


def issue(client, command="打开尾门"):
    run, item = task(client, command)
    assert item["status"] == "pending_confirm"
    assert item["evidence_status"] is None
    assert run["pending_confirmations"] == [item["confirmation"]]
    return run, item["confirmation"]["operation_id"]


def decide(client, operation, decision="confirm", role="driver"):
    return client.post(f"/api/v2/confirmations/{operation}", json={"decision": decision, "role": role})


def vehicle(client):
    return client.get("/api/v2/state").json()["vehicle"]


@pytest.mark.parametrize(("command", "field", "target"), [
    ("打开电动尾门", "trunk", "open"),
    ("打开左侧电动移门", "left_sliding_door", "open"),
    ("打开右侧侧滑门", "right_sliding_door", "open"),
    ("解锁车门", "door_lock", "unlocked"),
])
def test_dangerous_writes_wait_for_confirmation_and_update_trace(client, command, field, target):
    old = vehicle(client)[field]
    run, op = issue(client, command)
    assert vehicle(client)[field] == old
    response = decide(client, op)
    assert response.status_code == 200
    item = response.json()["task"]
    assert item["evidence_status"] == "verified"
    assert item["evidence"]["before"] == {field: old}
    assert item["evidence"]["after"] == {field: target}
    assert vehicle(client)[field] == target
    updated = client.get(f"/api/v2/runs/{run['run_id']}").json()
    assert updated["tasks"][0] == item
    assert updated["pending_confirmations"] == []
    assert [entry["type"] for entry in updated["trace"]] == ["task_finished", "confirmation_resolved"]
    assert updated["trace"][0]["task"]["status"] == "pending_confirm"
    assert updated["trace"][1]["task"]["status"] == "success"
    assert sum(entry["duration_ms"] for entry in updated["trace"]) == pytest.approx(item["duration_ms"], abs=0.001)
    assert updated["trace"][1]["route"] == item["route"] == "edge_fast_path"
    assert decide(client, op).json() == response.json()
    assert client.get(f"/api/v2/runs/{run['run_id']}").json() == updated


def test_concurrent_confirmation_is_consumed_once(client, monkeypatch):
    run, operation = issue(client)
    writes = []
    save = repo.save_state
    sync = Barrier(2)

    def counted(conn, state):
        writes.append(state.vehicle.trunk)
        save(conn, state)

    def submit(_):
        sync.wait(timeout=5)
        return decide(client, operation)

    monkeypatch.setattr(repo, "save_state", counted)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(submit, range(2))
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert writes == ["open"]
    assert len(client.get(f"/api/v2/runs/{run['run_id']}").json()["trace"]) == 2


def test_cancel_then_confirm_commits_no_vehicle_change(client):
    _, op = issue(client)
    assert decide(client, op, "cancel").json()["task"]["status"] == "cancelled"
    assert decide(client, op).json()["task"]["status"] == "cancelled"
    assert vehicle(client)["trunk"] == "closed"


def test_expired_confirmation_is_visible_on_read_and_leaves_vehicle_closed(client, monkeypatch):
    run, op = issue(client)
    deadline = repo.now() + timedelta(seconds=121)
    monkeypatch.setattr(repo, "now", lambda: deadline)
    current = client.get(f"/api/v2/runs/{run['run_id']}").json()
    assert current["tasks"][0]["status"] == "expired"
    response = decide(client, op)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "confirmation_expired"
    assert vehicle(client)["trunk"] == "closed"
    assert len(client.get(f"/api/v2/runs/{run['run_id']}").json()["trace"]) == 2


def test_expired_confirm_uses_server_deadline_at_time_of_action(client, monkeypatch):
    _, op = issue(client)
    future = repo.now() + timedelta(seconds=121)
    monkeypatch.setattr(repo, "now", lambda: future)
    response = decide(client, op)
    assert response.status_code == 409
    assert response.json()["result"]["task"]["status"] == "expired"
    assert vehicle(client)["trunk"] == "closed"


def test_role_and_parked_invariants_checked_again(client):
    denied = task(client, "打开尾门", "rear_passenger")[1]
    assert denied["error_code"] == "unauthorized"
    assert "尾门涉及车外安全" in denied["message"]
    assert "尾门仍关闭" in denied["message"]
    run, op = issue(client)
    wrong_zone = decide(client, op, role="rear_passenger")
    assert wrong_zone.status_code == 403
    assert "发起音区" in wrong_zone.json()["error"]["message"]
    client.post("/api/v2/demo/events", json={"event": "depart"}).raise_for_status()
    assert task(client, "打开尾门")[1]["error_code"] == "vehicle_not_parked"
    response = decide(client, op)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "vehicle_not_parked"
    assert client.get(f"/api/v2/runs/{run['run_id']}").json()["tasks"][0]["status"] == "rejected"
    client.post("/api/v2/demo/events", json={"event": "arrive"}).raise_for_status()
    assert decide(client, op).status_code == 409
    assert vehicle(client)["trunk"] == "closed"


def test_door_and_wiper_controls_and_unknown_role(client):
    assert task(client, "打开移门")[1]["status"] == "needs_clarification"
    assert task(client, "把雨刮调到高速")[1]["evidence_status"] == "verified"
    assert vehicle(client)["wiper"] == "high"
    assert task(client, "关闭雨刮")[1]["evidence_status"] == "verified"
    assert vehicle(client)["wiper"] == "off"
    assert task(client, "锁车门")[1]["evidence_status"] == "unchanged"
    invalid = client.post("/api/v2/runs", json={"user_input": "打开尾门", "role": "administrator"})
    assert invalid.status_code == 422
    assert vehicle(client)["trunk"] == "closed"


def test_demo_reset_preserves_history_and_retires_unresolved_confirmation(client):
    run, op = issue(client)
    task(client, "后排空调调到 23 度")
    db.reset_demo_data()
    assert vehicle(client)["climate"]["rear"] == 26
    response = decide(client, op)
    assert response.json()["task"]["status"] == "cancelled"
    assert response.json()["task"]["error_code"] == "demo_reset"
    assert client.get(f"/api/v2/runs/{run['run_id']}").status_code == 200
    assert vehicle(client)["trunk"] == "closed"


def test_failed_readback_rolls_back_and_records_failed_confirmation(client, monkeypatch):
    run, op = issue(client)
    read = repo.load_state

    def mismatched(conn):
        snapshot = read(conn)
        snapshot.vehicle.trunk = "closed"
        return snapshot

    monkeypatch.setattr(repo, "load_state", mismatched)
    response = decide(client, op)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "readback_mismatch"
    assert response.json()["result"]["task"]["evidence_status"] == "failed"
    monkeypatch.setattr(repo, "load_state", read)
    assert vehicle(client)["trunk"] == "closed"
    assert decide(client, op).json() == response.json()
    assert len(client.get(f"/api/v2/runs/{run['run_id']}").json()["trace"]) == 2
