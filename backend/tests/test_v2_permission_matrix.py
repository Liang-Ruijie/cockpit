"""Exercise the public run endpoint across role, motion, and simulated network states."""
from copy import deepcopy
from dataclasses import dataclass, field

import pytest

from app.services import v2_repository as repo


DRIVER = ("driver",)
PASSENGERS = ("driver", "rear_passenger")
EVERYONE = ("driver", "rear_passenger", "guest")


@dataclass(frozen=True)
class CapabilityCase:
    utterance: str
    intent: str
    roles: tuple[str, ...] = DRIVER
    parked_only: bool = False
    requires_network: bool = False
    confirmation: bool = False
    vehicle_target: dict[str, int | str] = field(default_factory=dict)
    initial_vehicle: tuple[str, str] | None = None


CAPABILITIES = [
    pytest.param(CapabilityCase("主驾空调调到24度", "climate.set",
                                vehicle_target={"climate.driver": 24}), id="climate-driver"),
    pytest.param(CapabilityCase("副驾空调调到24度", "climate.set",
                                vehicle_target={"climate.front_passenger": 24}), id="climate-front-passenger"),
    pytest.param(CapabilityCase("后排空调调到24度", "climate.set", roles=PASSENGERS,
                                vehicle_target={"climate.rear": 24}), id="climate-rear"),
    pytest.param(CapabilityCase("前排空调调到24度", "climate.set",
                                vehicle_target={"climate.driver": 24, "climate.front_passenger": 24}),
                 id="climate-front-group"),
    pytest.param(CapabilityCase("打开左侧电动移门", "sliding_door.open", parked_only=True, confirmation=True),
                 id="sliding-left-open"),
    pytest.param(CapabilityCase("关闭左侧电动移门", "sliding_door.close", parked_only=True,
                                vehicle_target={"left_sliding_door": "closed"},
                                initial_vehicle=("left_sliding_door", "open")), id="sliding-left-close"),
    pytest.param(CapabilityCase("打开右侧电动移门", "sliding_door.open", parked_only=True, confirmation=True),
                 id="sliding-right-open"),
    pytest.param(CapabilityCase("关闭右侧电动移门", "sliding_door.close", parked_only=True,
                                vehicle_target={"right_sliding_door": "closed"},
                                initial_vehicle=("right_sliding_door", "open")), id="sliding-right-close"),
    pytest.param(CapabilityCase("打开电动尾门", "trunk.open", parked_only=True, confirmation=True), id="trunk-open"),
    pytest.param(CapabilityCase("关闭电动尾门", "trunk.close", parked_only=True,
                                vehicle_target={"trunk": "closed"}, initial_vehicle=("trunk", "open")),
                 id="trunk-close"),
    pytest.param(CapabilityCase("锁好车门", "door.lock", vehicle_target={"door_lock": "locked"},
                                initial_vehicle=("door_lock", "unlocked")), id="door-lock"),
    pytest.param(CapabilityCase("解锁车门", "door.unlock", parked_only=True, confirmation=True), id="door-unlock"),
    pytest.param(CapabilityCase("打开雨刮", "wiper.set", vehicle_target={"wiper": "low"}), id="wiper-low"),
    pytest.param(CapabilityCase("把雨刮调到高速", "wiper.set", vehicle_target={"wiper": "high"}), id="wiper-high"),
    pytest.param(CapabilityCase("关闭雨刮", "wiper.set", vehicle_target={"wiper": "off"},
                                initial_vehicle=("wiper", "low")), id="wiper-off"),
    pytest.param(CapabilityCase("导航去武汉博物馆", "nav.start"), id="nav-start"),
    pytest.param(CapabilityCase("顺路找家咖啡店", "nav.search_along_route", roles=EVERYONE, requires_network=True),
                 id="nav-search"),
    pytest.param(CapabilityCase("上海今天天气怎么样", "weather.query", roles=EVERYONE), id="weather"),
    pytest.param(CapabilityCase("放首周杰伦的歌", "media.play", roles=EVERYONE, requires_network=True), id="media-play"),
    pytest.param(CapabilityCase("点杯冰美式", "order.coffee", roles=PASSENGERS, parked_only=True,
                                requires_network=True, confirmation=True), id="coffee-order"),
]


def _expected_error(case: CapabilityCase, role: str, motion: str, network_off: bool) -> str | None:
    # Offline services short-circuit before their handlers. When authorization is evaluated,
    # a prohibited role takes precedence over a parking requirement.
    if case.requires_network and network_off:
        return "network_unavailable"
    if role not in case.roles:
        return "unauthorized"
    if case.parked_only and motion == "moving":
        return "vehicle_not_parked"
    return None


def _vehicle_readback(before: dict, target: dict[str, int | str]) -> tuple[dict, dict]:
    expected = deepcopy(before)
    previous = {}
    for field_name, value in target.items():
        section, _, key = field_name.partition(".")
        fields = expected["climate"] if key else expected
        field = key or section
        previous[field_name] = fields[field]
        fields[field] = value
    return expected, previous


@pytest.mark.parametrize("role", EVERYONE)
@pytest.mark.parametrize("motion", ["parked", "moving"])
@pytest.mark.parametrize("network_off", [pytest.param(False, id="online"), pytest.param(True, id="offline")])
@pytest.mark.parametrize("case", CAPABILITIES)
def test_v2_permission_matrix(client, case, role, motion, network_off):
    # Moving setups must start with closed doors to pass the departure interlock.
    if case.initial_vehicle and (motion == "parked" or case.initial_vehicle[1] != "open"):
        field_name, value = case.initial_vehicle
        with repo.transaction() as conn:
            seeded = repo.load_state(conn)
            setattr(seeded.vehicle, field_name, value)
            repo.save_state(conn, seeded)
    if case.intent == "nav.search_along_route":
        setup = client.post("/api/v2/runs", json={"user_input": "导航去武汉园博园", "role": "driver"})
        assert setup.raise_for_status().json()["tasks"][0]["status"] == "success"
    if motion == "moving":
        client.post("/api/v2/demo/events", json={"event": "depart"}).raise_for_status()
    before = client.get("/api/v2/state").raise_for_status().json()
    assert before["vehicle"]["motion"] == motion

    response = client.post("/api/v2/runs", json={
        "user_input": case.utterance, "role": role, "network_off": network_off,
    })
    run = response.raise_for_status().json()
    [task] = run["tasks"]
    assert task["action"]["intent"] == case.intent
    assert run["role"] == role and run["network_off"] is network_off
    expected_error = _expected_error(case, role, motion, network_off)
    assert task["error_code"] == expected_error
    observed = client.get("/api/v2/state").raise_for_status().json()

    if expected_error:
        assert task["status"] == ("failed" if expected_error == "network_unavailable" else "rejected")
        assert task["confirmation"] is None
        assert run["pending_confirmations"] == []
        assert observed == before
        if case.intent == "nav.search_along_route":
            preview = task["data"]["navigation"]["candidates"]
            assert preview["source"] == "simulation" and preview["items"]
            assert preview["route_revision"] == before["navigation"]["revision"]
        elif case.intent == "media.play":
            with repo.connection() as conn:
                assert conn.execute("SELECT 1 FROM v2_sandbox_media").fetchone() is None
        return

    if case.confirmation:
        assert task["status"] == "pending_confirm"
        assert task["confirmation"]
        assert run["pending_confirmations"] == [task["confirmation"]]
        assert observed == before
        with repo.connection() as conn:
            operation = repo.load_operation(conn, task["confirmation"]["operation_id"])
            assert operation is not None and operation.role == role and operation.run_id == run["run_id"]
            if case.intent == "order.coffee":
                assert task["data"]["order"]["status"] == "preview"
                assert conn.execute("SELECT 1 FROM v2_sandbox_orders").fetchone() is None
        return

    assert task["status"] == "success"
    assert task["confirmation"] is None
    assert run["pending_confirmations"] == []
    vehicle, previous = _vehicle_readback(before["vehicle"], case.vehicle_target)
    assert observed["vehicle"] == vehicle
    if case.vehicle_target:
        # A driver may request locking after the vehicle already auto-locked at departure.
        evidence_status = "unchanged" if case.intent == "door.lock" and motion == "moving" else "verified"
        assert task["evidence_status"] == evidence_status
        assert task["evidence"] == {"source": "simulation", "before": previous, "after": case.vehicle_target}
    if case.intent == "nav.start":
        assert observed["navigation"] == task["data"]["navigation"]
        assert observed["navigation"]["destination"]["name"] == "武汉博物馆"
        assert observed["navigation"]["revision"] == before["navigation"]["revision"] + 1
    elif case.intent == "nav.search_along_route":
        batch = task["data"]["navigation"]["candidates"]
        assert batch["source"] == "simulation" and batch["items"]
        assert observed["navigation"] == before["navigation"] | {"candidates": batch}
    else:
        assert observed["navigation"] == before["navigation"]
        if case.intent == "weather.query":
            assert task["data"]["weather"]["source"] == "weather_sandbox"
            assert task["data"]["weather"]["place"] == "上海"
        elif case.intent == "media.play":
            assert task["data"]["media"] == {"title": "周杰伦的歌", "playback": "playing"}
