from datetime import datetime, timedelta, timezone

import pytest

from app.services import v2_repository as repo
from app.services.fast_intent import UNSAFE_CONTEXT


def send(client, text, session="voice-session", role="driver"):
    response = client.post("/api/v2/runs", json={
        "user_input": text, "session_id": session, "role": role,
    })
    assert response.status_code == 200, response.text
    return response.json()


def state(client):
    return client.get("/api/v2/state").json()


@pytest.mark.parametrize("answer", ["呃，那就调整到28°吧。", "28度"])
def test_reply_uses_previous_rear_zone_once(client, answer):
    previous = send(client, "后排的温度调整一下。")
    assert previous["tasks"][0]["status"] == "needs_clarification"
    assert previous["tasks"][0]["message"] == "后排空调想调到多少度？"
    result = send(client, answer)
    task, = result["tasks"]
    assert task["action"]["params"] == {"zone": "rear", "target_temp": 28}
    assert task["data"]["clarified_run_id"] == previous["run_id"]
    assert state(client)["vehicle"]["climate"] == {"driver": 26, "front_passenger": 26, "rear": 28}
    assert send(client, "29度")["tasks"][0]["status"] == "needs_clarification"
    assert state(client)["vehicle"]["climate"]["rear"] == 28


def test_benign_context_words_do_not_trigger_safety_guard(client):
    forget = "忘记我之前比较喜欢的能停车的店"
    assert not UNSAFE_CONTEXT.search(forget)
    assert not UNSAFE_CONTEXT.search("吃饭之后那就调到28度")
    assert send(client, "记住我喜欢好停车的店")["tasks"][0]["status"] == "success"
    task, = send(client, forget)["tasks"]
    assert task["status"] == "success"
    assert not task["data"]["prefer_easy_parking"]


def test_known_independent_search_executes_before_question_and_is_not_replayed(client):
    send(client, "导航去武汉园博园")
    result = send(client, "帮我把后排的温度调一下，然后找一个咖啡店。", role="rear_passenger")
    search, question = result["tasks"]
    assert search["action"]["intent"] == "nav.search_along_route"
    assert search["status"] == "success"
    assert question["status"] == "needs_clarification"
    assert question["message"] == "后排空调想调到多少度？"
    before = state(client)
    candidates = before["navigation"]["candidates"]
    assert len(candidates["items"]) == 3
    assert before["vehicle"]["climate"]["rear"] == 26

    completed = send(client, "28度", role="rear_passenger")
    task, = completed["tasks"]
    assert task["status"] == "success"
    assert task["action"]["intent"] == "climate.set"
    assert state(client)["navigation"]["candidates"] == candidates


@pytest.mark.parametrize("new_command", ["打开雨刮", "别开空调", "如果下雨就开雨刮", "先关门锁再开空调"])
def test_new_or_unsafe_command_replaces_question(client, new_command):
    send(client, "后排空调调一下")
    seen = send(client, new_command)["tasks"]
    assert seen[0]["status"] == ("success" if new_command == "打开雨刮" else "needs_clarification")
    assert send(client, "28度")["tasks"][0]["status"] == "needs_clarification"
    assert state(client)["vehicle"]["climate"]["rear"] == 26


def test_drafts_are_isolated_by_session_and_voice_zone_role(client):
    send(client, "后排空调调一下")
    assert send(client, "28度", session="other")["tasks"][0]["status"] == "needs_clarification"
    assert send(client, "28度", role="rear_passenger")["tasks"][0]["status"] == "needs_clarification"
    assert state(client)["vehicle"]["climate"]["rear"] == 26


def test_invalid_target_does_not_apply_and_can_be_retried_until_expiry(client, monkeypatch):
    clock = datetime(2026, 12, 4, tzinfo=timezone.utc)
    monkeypatch.setattr(repo, "now", lambda: clock)
    send(client, "后排空调调一下")
    clock += timedelta(seconds=59)
    assert send(client, "35度")["tasks"][0]["data"]["suggested_temperature"] == 32
    assert state(client)["vehicle"]["climate"]["rear"] == 26
    assert send(client, "28度")["tasks"][0]["status"] == "success"

    send(client, "后排空调调一下")
    clock += timedelta(seconds=60)
    assert send(client, "29度")["tasks"][0]["status"] == "needs_clarification"
    assert state(client)["vehicle"]["climate"]["rear"] == 28

@pytest.mark.parametrize("answer", ["好。", "可以", "调吧"])
def test_overrange_offer_requires_and_accepts_contextual_yes(client, answer):
    first = send(client, "把后排调到35度", role="rear_passenger")
    task, = first["tasks"]
    assert task["status"] == "needs_clarification"
    assert task["message"] == "后排空调最高支持 32 度，要为您调到 32 度吗？"
    assert state(client)["vehicle"]["climate"]["rear"] == 26
    confirmed, = send(client, answer, role="rear_passenger")["tasks"]
    assert confirmed["status"] == "success"
    assert confirmed["evidence"]["after"] == {"climate.rear": 32}
    assert state(client)["vehicle"]["climate"]["driver"] == 26


def test_lower_bound_offer_does_not_bypass_role_or_cancellation(client):
    blocked, = send(client, "主驾调到10度", role="rear_passenger")["tasks"]
    assert blocked["error_code"] == "unauthorized"
    offered, = send(client, "把后排调到10度")["tasks"]
    assert offered["data"]["suggested_temperature"] == 18
    send(client, "不用")
    assert send(client, "好")["tasks"][0]["status"] == "needs_clarification"
    assert state(client)["vehicle"]["climate"]["rear"] == 26


def test_wrong_role_reply_does_not_apply_or_consume_rear_draft(client):
    rear = send(client, "后排空调调一下", role="rear_passenger")
    before = state(client)
    wrong_role, = send(client, "那就调到28度")["tasks"]
    assert wrong_role["status"] == "needs_clarification"
    assert state(client) == before

    completed, = send(client, "28度", role="rear_passenger")["tasks"]
    assert completed["data"]["clarified_run_id"] == rear["run_id"]
    assert completed["evidence"]["after"] == {"climate.rear": 28}


def test_both_roles_can_finish_their_own_drafts_in_one_session(client):
    rear = send(client, "后排调到35度", role="rear_passenger")
    driver = send(client, "主驾空调调一下")
    main_task, = send(client, "23度")["tasks"]
    rear_task, = send(client, "可以", role="rear_passenger")["tasks"]
    assert main_task["data"]["clarified_run_id"] == driver["run_id"]
    assert main_task["evidence"]["after"] == {"climate.driver": 23}
    assert rear_task["data"]["clarified_run_id"] == rear["run_id"]
    assert rear_task["evidence"]["after"] == {"climate.rear": 32}


def test_existing_unscoped_draft_can_only_be_recovered_by_its_owner(client):
    rear = send(client, "后排空调调一下", role="rear_passenger")
    with repo.transaction() as conn:
        conn.execute("UPDATE v2_clarifications SET session_id = 'voice-session'")
    before = state(client)
    assert send(client, "28度")["tasks"][0]["status"] == "needs_clarification"
    assert state(client) == before
    completed, = send(client, "28度", role="rear_passenger")["tasks"]
    assert completed["data"]["clarified_run_id"] == rear["run_id"]
    assert completed["evidence"]["after"] == {"climate.rear": 28}


def test_wrong_role_cannot_accept_an_out_of_range_temperature_offer(client):
    rear = send(client, "后排调到35度", role="rear_passenger")
    before = state(client)
    assert send(client, "可以")["tasks"][0]["status"] == "needs_clarification"
    assert state(client) == before
    completed, = send(client, "可以", role="rear_passenger")["tasks"]
    assert completed["data"]["clarified_run_id"] == rear["run_id"]
    assert completed["evidence"]["after"] == {"climate.rear": 32}
