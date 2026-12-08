import json
import sqlite3
from contextlib import closing

from app.core import db
from app.services import navigation
from app.schemas.v2 import V2Error


def command(client, text, **options):
    response = client.post("/api/v2/runs", json={"user_input": text, **options})
    assert response.status_code == 200, response.text
    return response.json()


def state(client):
    response = client.get("/api/v2/state")
    assert response.status_code == 200
    return response.json()


def test_complete_garden_expo_journey_and_offline_variant(client):
    command(client, "导航去武汉园博园")
    parked = state(client)
    assert parked["vehicle"]["motion"] == "parked"
    assert parked["navigation"]["eta_minutes"] == 32
    client.post("/api/v2/demo/events", json={"event": "depart"}).raise_for_status()
    mixed = command(client, "把后排空调调到 24 度，顺路找家好停车的咖啡店", role="rear_passenger")
    assert mixed["route"] == "hybrid"
    climate, search = mixed["tasks"]
    assert climate["evidence_status"] == "verified"
    assert climate["evidence"]["after"] == {"climate.rear": 24}
    assert climate["route"] == "edge_fast_path"
    assert search["route"] == "local_simulation"
    assert mixed["cards"][0]["type"] == "route_candidates"
    assert mixed["cards"][0]["task_id"] == search["task_id"]
    batch = mixed["cards"][0]["navigation"]["candidates"]
    assert len(batch["items"]) == 3
    assert batch["items"][2]["parking"] is None
    command(client, "第二家", role="rear_passenger", candidate_batch_id=batch["id"])
    updated = state(client)
    assert updated["navigation"]["destination"]["name"] == "武汉园博园"
    [waypoint] = updated["navigation"]["waypoints"]
    assert waypoint == {key: batch["items"][1][key] for key in ("id", "name", "location", "address")}
    assert updated["navigation"]["eta_minutes"] == 38
    assert updated["vehicle"]["climate"] == {"driver": 26, "front_passenger": 26, "rear": 24}

    offline = command(client, "把前排空调调到 22 度，顺路再找个充电站", network_off=True)
    assert [task["status"] for task in offline["tasks"]] == ["success", "failed"]
    assert offline["tasks"][1]["error_code"] == "network_unavailable"
    assert state(client)["navigation"] == updated["navigation"]
    assert state(client)["vehicle"]["climate"] == {"driver": 22, "front_passenger": 22, "rear": 24}

    client.post("/api/v2/demo/events", json={"event": "arrive"}).raise_for_status()
    pending = command(client, "打开电动尾门")
    op = pending["tasks"][0]["confirmation"]["operation_id"]
    assert state(client)["vehicle"]["trunk"] == "closed"
    result = client.post(f"/api/v2/confirmations/{op}", json={"decision": "confirm", "role": "driver"})
    assert result.status_code == 200
    assert state(client)["vehicle"]["trunk"] == "open"
    assert state(client)["navigation"]["status"] == "arrived"


def test_candidate_selection_rejects_invalid_stale_and_consumed_batches(client):
    command(client, "导航去武汉园博园")
    command(client, "顺路找咖啡店")
    old_batch = state(client)["navigation"]["candidates"]["id"]
    assert command(client, "第九家")["tasks"][0]["error_code"] == "invalid_candidate"
    command(client, "导航去武汉博物馆")
    command(client, "顺路找咖啡店")
    assert command(client, "第二家", candidate_batch_id=old_batch)["tasks"][0]["error_code"] == "stale_candidates"
    assert state(client)["navigation"]["waypoints"] == []
    assert command(client, "第二家", role="rear_passenger")["tasks"][0]["status"] == "success"
    assert command(client, "第二家", role="rear_passenger")["tasks"][0]["error_code"] == "stale_candidates"


def test_failed_route_update_keeps_candidate_and_old_route(client, monkeypatch):
    command(client, "导航去武汉园博园")
    command(client, "顺路找咖啡店")
    previous = state(client)["navigation"]

    def fail(*args):
        raise V2Error("route_update_failed", "模拟算路失败")

    monkeypatch.setattr(navigation, "_eta_with_waypoint", fail)
    task = command(client, "第二家")["tasks"][0]
    assert task["error_code"] == "route_update_failed"
    assert state(client)["navigation"] == previous


def test_roles_bound_to_route_and_temperature_scope(client):
    rear = {"role": "rear_passenger"}
    assert command(client, "导航去武汉园博园", **rear)["tasks"][0]["error_code"] == "unauthorized"
    assert command(client, "前排空调调到 22 度", **rear)["tasks"][0]["error_code"] == "unauthorized"
    assert command(client, "副驾空调调到 22 度", **rear)["tasks"][0]["error_code"] == "unauthorized"
    assert command(client, "后排空调调到 24 度", role="guest")["tasks"][0]["error_code"] == "unauthorized"
    assert command(client, "后排空调调到 24 度", **rear)["tasks"][0]["evidence_status"] == "verified"
    assert command(client, "副驾空调调到 22 度")["tasks"][0]["evidence_status"] == "verified"
    assert state(client)["vehicle"]["climate"] == {"driver": 26, "front_passenger": 22, "rear": 24}


def test_v2_upgrade_preserves_archived_data_and_retires_legacy_endpoints(client, monkeypatch, tmp_path):
    legacy_path = tmp_path / "legacy.sqlite"
    with closing(sqlite3.connect(legacy_path)) as conn, conn:
        conn.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, summary TEXT)")
        conn.execute("INSERT INTO runs VALUES ('old-v1-run', 'historical result')")

    monkeypatch.setattr(db, "DB_PATH", legacy_path)
    db.init_db()
    run = command(client, "后排空调调到24度")
    db.init_db()
    assert state(client)["vehicle"]["climate"]["rear"] == 24
    assert client.get(f"/api/v2/runs/{run['run_id']}").raise_for_status().json() == run
    trace = client.get(f"/api/v2/runs/{run['run_id']}/trace.jsonl").raise_for_status().text
    assert json.loads(trace.splitlines()[0])["schema_version"] == "2"
    assert client.post("/api/v1/runs", json={"user_input": "旧接口"}).status_code in (404, 405)
    assert client.get("/api/v1/climate").status_code == 404
    assert client.get("/v1.html").status_code == 404
    assert client.get("/api/v2/runs/old-v1-run").status_code == 404

    db.reset_demo_data()
    with closing(db.get_conn()) as conn:
        row = conn.execute("SELECT summary FROM runs WHERE run_id = 'old-v1-run'").fetchone()
        assert row["summary"] == "historical result"


def test_independent_vehicle_and_navigation_actions_mix(client):
    started = command(client, "锁好车门，导航去武汉园博园")
    assert started["route"] == "hybrid"
    assert [task["action"]["intent"] for task in started["tasks"]] == ["door.lock", "nav.start"]
    assert [task["status"] for task in started["tasks"]] == ["success", "success"]

    mixed = command(client, "打开雨刮，顺路找个充电站")
    assert [task["status"] for task in mixed["tasks"]] == ["success", "success"]
    assert state(client)["vehicle"]["wiper"] == "low"
    assert mixed["cards"][0]["navigation"]["candidates"]["items"][0]["name"] == "汽车城站周边充电点"

    mixed = command(client, "打开后备箱顺路找咖啡")
    assert [task["status"] for task in mixed["tasks"]] == ["pending_confirm", "success"]
    assert state(client)["vehicle"]["trunk"] == "closed"

    separate_zones = command(client, "主驾空调调到22度，同时后排空调调到24度")
    assert [task["status"] for task in separate_zones["tasks"]] == ["success", "success"]
    assert state(client)["vehicle"]["climate"] == {"driver": 22, "front_passenger": 26, "rear": 24}


def test_dependent_or_conflicting_actions_do_not_apply_partially(client):
    before = state(client)
    for text in (
        "查到咖啡店之后再调到22度",
        "前排空调调到24度，主驾空调调到23度",
        "打开雨刮，关闭雨刮",
        "导航到汉口站再打开尾门",
    ):
        tasks = command(client, text)["tasks"]
        assert [task["status"] for task in tasks] == ["needs_clarification"]
        assert state(client) == before


def test_only_preconfigured_destinations_have_simulated_routes(client):
    known = {"于田大厦": 12, "上海汽车博览公园": 15, "武汉园博园": 32, "武汉博物馆": 28}
    for name in known:
        task = command(client, f"导航去{name}", network_off=True)["tasks"][0]
        assert task["status"] == "success"
        route = task["data"]["navigation"]
        assert route["source"] == "simulation"
        assert route["destination"]["name"] == name
        assert route["origin"]["name"] == "安亭旭辉公元附近"
        assert route["eta_minutes"] == known[name]
    assert command(client, "顺路找家咖啡")["tasks"][0]["status"] == "success"
    assert command(client, "选第二家")["tasks"][0]["status"] == "success"

    previous = state(client)
    for name in ("光谷广场", "汉口站", "武汉站 (西广场)"):
        for offline in (True, False):
            task, = command(client, f"导航去{name}", network_off=offline)["tasks"]
            assert task["error_code"] == "demo_destination_only"
            assert task["data"] is None
            assert state(client) == previous
    assert command(client, "导航去随便")["tasks"][0]["error_code"] == "invalid_destination"
    assert command(client, "导航去<script>")["tasks"][0]["error_code"] == "invalid_destination"
    assert state(client) == previous


def test_saved_parking_preference_changes_order_badges_and_ordinal(client):
    command(client, "导航去武汉园博园")
    baseline = command(client, "顺路找家咖啡店")["cards"][0]["navigation"]["candidates"]
    assert baseline["items"][0]["name"] == "星巴克（嘉定汽车城创新港店）"
    assert not any(point["matches_parking_preference"] for point in baseline["items"])

    saved = command(client, "记住我喜欢好停车的店", network_off=True)
    assert saved["tasks"][0]["data"] == {"prefer_easy_parking": True}
    db.init_db()  # The next run reads the preference from the same persistent SQLite store.
    ranked = command(client, "顺路找家咖啡店")["cards"][0]["navigation"]["candidates"]
    assert [point["name"] for point in ranked["items"]] == ["星巴克（上海嘉亭荟店）", "星巴克（嘉定汽车城创新港店）", "星巴克（安亭老街店）"]
    assert [point["matches_parking_preference"] for point in ranked["items"]] == [True, True, False]
    assert command(client, "选第一家", candidate_batch_id=baseline["id"])["tasks"][0]["error_code"] == "stale_candidates"
    command(client, "选第一家", candidate_batch_id=ranked["id"])
    assert state(client)["navigation"]["waypoints"][0]["name"] == "星巴克（上海嘉亭荟店）"

    command(client, "忘记我喜欢好停车的店")
    command(client, "导航去武汉园博园")
    cleared = command(client, "顺路找家咖啡店")["cards"][0]["navigation"]["candidates"]
    assert [point["name"] for point in cleared["items"]] == [point["name"] for point in baseline["items"]]
    assert not any(point["matches_parking_preference"] for point in cleared["items"])


def test_arrival_suggestion_only_on_transition_never_creates_a_vehicle_operation(client):
    command(client, "导航去武汉园博园")
    command(client, "顺路找家咖啡店")
    command(client, "第二家")
    client.post("/api/v2/demo/events", json={"event": "depart"}).raise_for_status()
    before = state(client)
    arrived = client.post("/api/v2/demo/events", json={"event": "arrive"}).raise_for_status().json()
    assert arrived["suggestion"] == "已抵达武汉园博园，需要打开电动尾门或找附近好停车的店吗？"
    assert arrived["vehicle"] == before["vehicle"] | {"motion": "parked"}
    assert arrived["navigation"] == before["navigation"] | {
        "status": "arrived", "revision": before["navigation"]["revision"] + 1, "candidates": None,
    }
    with closing(db.get_conn()) as conn:
        assert conn.execute("SELECT count(*) FROM v2_operations").fetchone()[0] == 0
    assert client.post("/api/v2/demo/events", json={"event": "arrive"}).json()["suggestion"] is None


def test_driving_demo_can_adjust_rear_temperature_and_park_without_ending_route(client):
    def event(name):
        return client.post("/api/v2/demo/events", json={"event": name}).raise_for_status().json()

    def decide(operation, decision, role="driver"):
        return client.post(
            f"/api/v2/confirmations/{operation}", json={"decision": decision, "role": role},
        )

    command(client, "导航去武汉园博园")
    command(client, "顺路找家咖啡店")
    route = state(client)["navigation"]
    assert route["status"] == "active" and route["candidates"]

    def request_tailgate():
        [pending] = command(client, "打开电动尾门")["pending_confirmations"]
        return pending["operation_id"]

    to_cancel = request_tailgate()
    assert event("depart")["vehicle"]["motion"] == "moving"

    [climate] = command(client, "把后排空调调到24度", role="rear_passenger")["tasks"]
    assert climate["evidence_status"] == "verified"
    assert climate["evidence"]["after"] == {"climate.rear": 24}
    for role, code in (("rear_passenger", "unauthorized"), ("driver", "vehicle_not_parked")):
        run = command(client, "打开电动尾门", role=role)
        assert run["tasks"][0]["error_code"] == code
        assert run["pending_confirmations"] == []

    assert decide(to_cancel, "cancel", role="rear_passenger").status_code == 403
    cancelled = decide(to_cancel, "cancel").raise_for_status().json()
    assert cancelled["task"]["status"] == "cancelled"
    assert state(client)["vehicle"]["trunk"] == "closed"

    parked = event("park")
    assert parked["vehicle"]["motion"] == "parked"
    assert parked["navigation"] == route
    assert parked["suggestion"] is None

    to_confirm = request_tailgate()
    event("depart")
    event("park")
    confirmed = decide(to_confirm, "confirm").raise_for_status().json()
    assert confirmed["task"]["evidence_status"] == "verified"
    assert state(client)["vehicle"]["trunk"] == "open"
    assert state(client)["navigation"] == route

    arrived = event("arrive")
    assert arrived["navigation"]["status"] == "arrived"
    assert arrived["navigation"]["candidates"] is None
    assert arrived["suggestion"].startswith("已抵达武汉园博园")


def test_rear_passenger_removes_only_the_requested_waypoint_while_driving(client):
    command(client, "导航去武汉园博园")
    for keyword in ("咖啡店", "充电站"):
        command(client, f"顺路找{keyword}")
        command(client, "第一家", role="rear_passenger")
    before = state(client)["navigation"]
    client.post("/api/v2/demo/events", json={"event": "depart"}).raise_for_status()

    for text, role in (("别删除第一个途经点", "driver"),
                       ("如果下雨就删除第一个途经点", "driver"),
                       ("取消第一个途经点", "guest")):
        assert command(client, text, role=role)["tasks"][0]["status"] != "success"
    assert state(client)["navigation"] == before

    result = command(client, "把第一个途经点取消", role="rear_passenger", network_off=True)
    task = result["tasks"][0]
    assert task["status"] == "success"
    assert before["waypoints"][0]["name"] in task["message"]
    after = state(client)["navigation"]
    assert after["waypoints"] == before["waypoints"][1:]
    assert after["destination"] == before["destination"]
    assert after["origin"] == before["origin"]
    assert after["revision"] == before["revision"] + 1
    assert after["eta_minutes"] == 37
    assert after["candidates"] is None


def test_remove_waypoint_by_name_does_not_guess_ambiguous_target(client):
    command(client, "导航去武汉园博园")
    for _ in range(2):
        command(client, "顺路找咖啡店")
        command(client, "第一家")
    before = state(client)["navigation"]
    ambiguous = command(client, "删除星巴克")["tasks"][0]
    assert ambiguous["status"] == "needs_clarification"
    assert state(client)["navigation"] == before

    removed = command(client, "取消嘉亭荟店这个途经点")["tasks"][0]
    assert removed["status"] == "success"
    assert state(client)["navigation"]["waypoints"] == before["waypoints"][:1]
