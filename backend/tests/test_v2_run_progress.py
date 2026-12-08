import json

from app.schemas.v2 import RunCreate
from app.services import navigation, v2_orchestrator, v2_repository as repo


def test_progress_runs_after_the_temperature_is_committed_and_before_lookup(client, monkeypatch):
    client.post("/api/v2/runs", json={"user_input": "导航去武汉园博园"}).raise_for_status()
    progress = []
    original = navigation.search_route

    def search(*args, **kwargs):
        assert [task.action.intent for task in progress] == ["climate.set"]
        return original(*args, **kwargs)

    def committed(task):
        with repo.connection() as conn:
            assert repo.load_state(conn).vehicle.climate.rear == 24
        assert task.evidence.after == {"climate.rear": 24}
        progress.append(task)

    monkeypatch.setattr(navigation, "search_route", search)
    run = v2_orchestrator.run(RunCreate(
        user_input="后排调到24度，顺路找家咖啡店", role="rear_passenger",
    ), on_progress=committed)
    assert [task.status for task in run.tasks] == ["success", "success"]


def test_stream_returns_verified_progress_and_one_persisted_result(client):
    client.post("/api/v2/runs", json={"user_input": "导航去武汉园博园"}).raise_for_status()
    response = client.post("/api/v2/runs/stream", json={
        "user_input": "后排调到24度，顺路找家咖啡店", "role": "rear_passenger",
    }).raise_for_status()
    assert response.headers["content-type"] == "application/x-ndjson"
    partial, complete = map(json.loads, response.text.splitlines())
    assert partial["type"] == "progress"
    assert partial["task"]["evidence_status"] == "verified"
    assert complete["type"] == "complete"
    record = complete["record"]
    assert record["tasks"][0] == partial["task"]
    saved = client.get(f"/api/v2/runs/{record['run_id']}").raise_for_status().json()
    assert saved == record
