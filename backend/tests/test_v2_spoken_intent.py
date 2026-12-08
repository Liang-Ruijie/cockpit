import pytest

from app.services import v2_repository as repo
from app.services.fast_intent import independent, local_plan


def test_spoken_filler_and_punctuation_do_not_block_climate() -> None:
    for utterance in ("嗯，把空调调到24度。", "好的，把空调调到 24 度，谢谢。", "把空调调到二十四度吧。"):
        planned = local_plan(utterance)
        assert len(planned) == 1
        _, action = planned[0]
        assert action is not None
        assert action.intent == "climate.set"
        assert action.params == {"zone": "driver", "target_temp": 24}


def test_three_independent_commands_in_one_utterance() -> None:
    planned = local_plan("打开雨刮，把主驾空调调到24度，顺路找家咖啡店")
    assert len(planned) == 3
    actions = [action for _, action in planned]
    assert all(action is not None for action in actions)
    assert [action.intent for action in actions if action] == [
        "wiper.set",
        "climate.set",
        "nav.search_along_route",
    ]
    assert independent([action for action in actions if action is not None])


@pytest.mark.parametrize(("fourth_clause", "rear_target"), [("", 26), ("，后排空调调到23度", 23)])
def test_compound_run_executes_and_persists_independent_actions(client, fourth_clause, rear_target):
    client.post("/api/v2/runs", json={"user_input": "导航去武汉园博园"}).raise_for_status()
    run = client.post("/api/v2/runs", json={
        "user_input": f"打开雨刮，把主驾空调调到24度，顺路找家咖啡店{fourth_clause}",
    }).raise_for_status().json()

    intents = ["wiper.set", "climate.set", "nav.search_along_route"]
    if fourth_clause:
        intents.insert(2, "climate.set")
    assert [task["action"]["intent"] for task in run["tasks"]] == intents
    assert all(task["status"] == "success" for task in run["tasks"])
    assert [event["task_id"] for event in run["trace"]] == [task["task_id"] for task in run["tasks"]]
    assert run["tasks"][0]["evidence"]["after"] == {"wiper": "low"}
    assert run["tasks"][1]["evidence"]["after"] == {"climate.driver": 24}
    if fourth_clause:
        assert run["tasks"][2]["evidence"]["after"] == {"climate.rear": 23}

    state = client.get("/api/v2/state").raise_for_status().json()
    assert state["vehicle"]["wiper"] == "low"
    assert state["vehicle"]["climate"] == {"driver": 24, "front_passenger": 26, "rear": rear_target}
    assert state["navigation"]["destination"]["name"] == "武汉园博园"
    batch = state["navigation"]["candidates"]
    assert [item["name"] for item in batch["items"]] == ["星巴克（嘉定汽车城创新港店）", "星巴克（上海嘉亭荟店）", "星巴克（安亭老街店）"]
    assert batch == run["cards"][0]["navigation"]["candidates"]
    assert client.get(f"/api/v2/runs/{run['run_id']}").raise_for_status().json() == run

    # Reopen SQLite independently of the request and confirm that state and run were saved.
    with repo.connection() as conn:
        assert repo.load_state(conn).model_dump(mode="json") == state
        assert repo.load_run(conn, run["run_id"]).model_dump(mode="json") == run


@pytest.mark.parametrize("utterance", [
    pytest.param("把主驾空调调到22度，再把主驾空调调到24度", id="same-zone"),
    pytest.param("打开雨刮，把主驾空调调到22度，顺路找家咖啡店，再把前排空调调到24度",
                 id="overlapping-zone-in-fourth-action"),
    pytest.param("先关门锁再开空调", id="spoken-sequence"),
    pytest.param("先打开雨刮，再把主驾空调调到24度", id="sequence-with-supported-actions"),
    pytest.param("如果下雨就开雨刮", id="condition"),
])
def test_compound_run_asks_for_clarification_without_executing(client, monkeypatch, utterance):
    client.post("/api/v2/runs", json={"user_input": "导航去武汉园博园"}).raise_for_status()
    before = client.get("/api/v2/state").raise_for_status().json()
    monkeypatch.setattr(repo, "save_state", lambda *args: pytest.fail("Clarification must not write state"))
    result = client.post("/api/v2/runs", json={"user_input": utterance}).raise_for_status().json()

    task, = result["tasks"]
    assert task["action"]["intent"] == "clarify"
    assert task["status"] == "needs_clarification"
    assert task["evidence"] is None
    assert result["pending_confirmations"] == []
    assert result["cards"] == []
    assert client.get("/api/v2/state").raise_for_status().json() == before


def test_transcribed_hesitation_and_degree_symbol_keep_air_conditioning_on_fast_path(client):
    response = client.post("/api/v2/runs", json={"user_input": "呃，空调调到24°。"}).raise_for_status()
    task, = response.json()["tasks"]
    assert task["route"] == "edge_fast_path"
    assert task["evidence"]["after"] == {"climate.driver": 24}


def test_spoken_slide_door_alias_reaches_backend_confirmation(client):
    response = client.post("/api/v2/runs", json={"user_input": "左侧滑门开一下"}).raise_for_status()
    task, = response.json()["tasks"]
    assert task["action"]["params"] == {"side": "left"}
    assert task["status"] == "pending_confirm"
    assert client.get("/api/v2/state").raise_for_status().json()["vehicle"]["left_sliding_door"] == "closed"


def test_offline_mix_preserves_explicit_door_action_and_reports_coffee_order(client):
    run = client.post("/api/v2/runs", json={
        "user_input": "打开左侧侧门，然后去点杯咖啡吧。",
        "network_off": True,
    }).raise_for_status().json()
    assert [task["status"] for task in run["tasks"]] == ["pending_confirm", "failed"]
    assert run["tasks"][1]["error_code"] == "network_unavailable"
    assert client.get("/api/v2/state").raise_for_status().json()["vehicle"]["left_sliding_door"] == "closed"
