"""Vehicle writes enter through the same role and safety checks from every route."""
from dataclasses import dataclass
from sqlite3 import Connection

from ..core.config import CLIMATE_MODES, CLIMATE_TEMP_MAX, CLIMATE_TEMP_MIN
from ..schemas.v2 import Action, Evidence, Role, State, V2Error, Vehicle
from . import v2_repository as repo


@dataclass(frozen=True)
class Capability:
    require_confirm: bool = False
    require_parked: bool = False


CAPABILITY_REGISTRY = {
    "climate.set": Capability(),
    "trunk.open": Capability(require_confirm=True, require_parked=True),
    "trunk.close": Capability(require_parked=True),
    "sliding_door.open": Capability(require_confirm=True, require_parked=True),
    "sliding_door.close": Capability(require_parked=True),
    "door.unlock": Capability(require_confirm=True, require_parked=True),
    "door.close": Capability(require_parked=True),
    "door.lock": Capability(),
    "wiper.set": Capability(),
}
ZONE_LABELS = {"driver": "主驾", "front_passenger": "副驾", "rear": "后排", "front": "前排"}


WIPER_LABELS = {"off": "关闭", "low": "低速", "high": "高速"}


BODY_PART_LABELS = {
    "left_sliding_door": "左侧移门", "right_sliding_door": "右侧移门", "trunk": "尾门",
}


def open_body_parts(vehicle: Vehicle) -> list[str]:
    return [label for field, label in BODY_PART_LABELS.items() if getattr(vehicle, field) == "open"]


def check_access(action: Action, role: Role, state: State) -> Capability:
    capability = CAPABILITY_REGISTRY[action.intent]
    rear_comfort = action.intent == "climate.set" and action.params.get("zone") == "rear"
    if role != "driver" and not (role == "rear_passenger" and rear_comfort):
        if role == "rear_passenger" and action.intent == "trunk.open":
            status = "尾门仍关闭" if state.vehicle.trunk == "closed" else "尾门当前已开启，状态未改变"
            raise V2Error("unauthorized", f"尾门涉及车外安全，后排无权开启。{status}，请由主驾在驻车后确认。", 403)
        raise V2Error("unauthorized", "当前角色无权执行该车控操作。", 403)
    if capability.require_parked and state.vehicle.motion != "parked":
        raise V2Error("vehicle_not_parked", "当前车辆未驻车，操作不可用。")
    if (action.intent == "sliding_door.open" and action.params.get("side") == "left"
            and state.vehicle.charge_port == "open"):
        raise V2Error("charge_port_open", "充电口盖未关闭，无法打开左侧移门。", 422)
    if action.intent == "door.lock" and (open_parts := open_body_parts(state.vehicle)):
        raise V2Error("body_open", f"请先关闭{'、'.join(open_parts)}后再锁车。", 422)
    return capability


def supported_temperature(target: int) -> bool:
    return CLIMATE_TEMP_MIN <= target <= CLIMATE_TEMP_MAX or target in CLIMATE_MODES.values()


def temperature_label(target: int) -> str:
    return next((mode for mode, value in CLIMATE_MODES.items() if value == target), f"{target}°C")


def target_fields(action: Action, state: State) -> tuple[dict, str]:
    intent = action.intent
    if intent == "climate.set":
        zone = action.params.get("zone")
        target = action.params.get("target_temp")
        if zone in ZONE_LABELS and type(action.params.get("delta_temp")) is int:
            zones = ("driver", "front_passenger") if zone == "front" else (zone,)
            temperatures = {
                name: min(CLIMATE_TEMP_MAX, max(CLIMATE_TEMP_MIN, getattr(state.vehicle.climate, name) + action.params["delta_temp"]))
                for name in zones
            }
            description = "，".join(f"{ZONE_LABELS[name]}目标温度为 {temp} 度" for name, temp in temperatures.items())
            return {f"climate.{name}": temp for name, temp in temperatures.items()}, description
        if zone not in ZONE_LABELS or type(target) is not int or not supported_temperature(target):
            raise V2Error("invalid_param", f"请选择温区和 {CLIMATE_TEMP_MIN}–{CLIMATE_TEMP_MAX} 度之间的温度，或选择 LO / HI。", 422)
        zones = ("driver", "front_passenger") if zone == "front" else (zone,)
        return {f"climate.{name}": target for name in zones}, f"{ZONE_LABELS[zone]}目标温度为 {target} 度"
    if intent.startswith("sliding_door."):
        side = action.params.get("side")
        if side not in ("left", "right"):
            raise V2Error("side_required", "请选择左侧或右侧移门。", 422)
        name = "左侧移门" if side == "left" else "右侧移门"
        opened = intent == "sliding_door.open"
        return {f"{side}_sliding_door": "open" if opened else "closed"}, name + ("已打开" if opened else "已关闭")
    if intent.startswith("trunk."):
        opened = intent == "trunk.open"
        return {"trunk": "open" if opened else "closed"}, "尾门已打开" if opened else "尾门已关闭"
    if intent == "door.close":
        scope = action.params.get("scope")
        if scope not in ("sliding", "all"):
            raise V2Error("invalid_param", "请选择要关闭的电动门范围。", 422)
        fields = (
            field for field in BODY_PART_LABELS if scope == "all" or field != "trunk"
        )
        targets = {field: "closed" for field in fields}
        open_targets = {field: value for field, value in targets.items() if getattr(state.vehicle, field) == "open"}
        note = "尾门仍开启。" if scope == "sliding" and state.vehicle.trunk == "open" else ""
        return open_targets or targets, note
    if intent.startswith("door."):
        unlocked = intent == "door.unlock"
        return {"door_lock": "unlocked" if unlocked else "locked"}, "车门已解锁" if unlocked else "车门已锁"
    mode = action.params.get("mode")
    if not isinstance(mode, str) or mode not in WIPER_LABELS:
        raise V2Error("invalid_param", "请选择雨刮关闭、低速或高速。", 422)
    return {"wiper": mode}, "雨刮状态为" + WIPER_LABELS[mode]


def _read_fields(state: State, target: dict) -> dict:
    return {key: getattr(state.vehicle.climate, key.split(".", 1)[1]) if key.startswith("climate.")
            else getattr(state.vehicle, key) for key in target}


def apply_and_verify(conn: Connection, state: State, target: dict) -> tuple[str, Evidence]:
    before = _read_fields(state, target)
    if before == target:
        return "unchanged", Evidence(before=before, after=before)
    for key, value in target.items():
        if key.startswith("climate."):
            setattr(state.vehicle.climate, key.split(".", 1)[1], value)
        else:
            setattr(state.vehicle, key, value)
    repo.save_state(conn, state)
    after = _read_fields(repo.load_state(conn), target)
    if after != target:
        raise V2Error("readback_mismatch", "模拟车况读回与目标不一致。", 500)
    return "verified", Evidence(before=before, after=after)
