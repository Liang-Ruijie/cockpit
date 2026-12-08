"""Read-only trip planning with an explicit Shanghai simulation fallback."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from math import ceil
import re
from unicodedata import normalize
from uuid import uuid4

from ..core import config
from ..schemas.v2 import Action, Candidate, CandidateBatch, Coordinate, DriveStep, Navigation, Point, Role, V2Error
from . import amap


ORIGIN = Point(id="anting_xuhui_origin", name="安亭旭辉公元附近", location=(121.1456, 31.2626))
OFFICE = Point(id="yutian_tower", name="于田大厦", location=(121.1693, 31.2831),
               address="上海市嘉定区安亭镇于田南路 111 号")
HONGQIAO = Point(id="hongqiao_station", name="上海虹桥站", location=(121.3278, 31.1948))
DESTINATIONS = {
    "于田大厦": (OFFICE, 12), "旭辉": (ORIGIN, 12), "安亭旭辉公元": (ORIGIN, 12),
    "安亭旭辉公元附近": (ORIGIN, 12), "上海虹桥站": (HONGQIAO, 35),
    "上海汽车博览公园": (Point(id="auto_expo_park", name="上海汽车博览公园", location=(121.1605, 31.2796)), 15),
    "上海汽车博物馆": (Point(id="shanghai_auto_museum", name="上海汽车博物馆", location=(121.1634, 31.2817)), 16),
    "武汉园博园": (Point(id="garden_expo", name="武汉园博园"), 32),
    "武汉博物馆": (Point(id="wuhan_museum", name="武汉博物馆"), 28),
}
# Local rehearsal geometry for the longer Anting–Hongqiao route. All points
# are illustrative GCJ-02 coordinates, independent of external map services.
HONGQIAO_DEMO: list[Coordinate] = [
    OFFICE.location, (121.171, 31.290), (121.177, 31.315), (121.194, 31.321),
    (121.218, 31.318), (121.235, 31.309), (121.243, 31.296), (121.251, 31.279),
    (121.262, 31.270), (121.276, 31.267), (121.292, 31.259), (121.303, 31.243),
    (121.309, 31.229), (121.314, 31.212), (121.32, 31.198), HONGQIAO.location,
]
GEO_ADDRESSES = {"于田大厦": "上海市嘉定区安亭镇于田南路111号",
                 "旭辉": "上海市嘉定区安亭镇德友路77号", "安亭旭辉公元": "上海市嘉定区安亭镇德友路77号",
                 "安亭旭辉公元附近": "上海市嘉定区安亭镇德友路77号"}
KEYWORDS = {"coffee": "咖啡", "charging": "充电站", "restaurant": "餐厅"}
LOCATIONS = {
    "coffee": [(121.1805, 31.2948), (121.1574, 31.2902), (121.1550, 31.2977)],
    "charging": [(121.1690, 31.2850), (121.1660, 31.2675), (121.1575, 31.2905)],
    "restaurant": [(121.1684, 31.2843), (121.1571, 31.2899), (121.1545, 31.2970)],
}
LABELS = {
    "coffee": ["星巴克（嘉定汽车城创新港店）", "星巴克（上海嘉亭荟店）", "星巴克（安亭老街店）"],
    "charging": ["汽车城站周边充电点", "安亭新镇周边充电点", "嘉亭荟周边充电点"],
    "restaurant": ["汽车城站周边餐厅", "嘉亭荟周边餐厅", "安亭老街周边餐厅"],
}
DEFAULT_DETOURS = (4, 6, 8)
CHARGING_DETOURS = (5, 7, 10)
PARKING = ("有停车位", "有地面车位", None)
PARKING_PRIORITY = {"有地面车位": 0, "有停车位": 1, "附近有停车场": 2}


def authorize(intent: str, role: Role) -> None:
    if role == "driver" or intent == "nav.search_along_route":
        return
    if role == "rear_passenger" and intent in {"nav.add_waypoint", "nav.remove_waypoint"}:
        return
    raise V2Error("unauthorized", "当前角色无权更新路线。", 403)


def _destination(name: str) -> str:
    name = " ".join(normalize("NFKC", name).split())
    if (not re.fullmatch(r"[\w· ()\-]{1,35}", name) or not any(c.isalpha() for c in name)
            or name in {"这里", "那里", "随便", "随便哪里", "目的地", "某地", "不知道"}):
        raise V2Error("invalid_destination", "请提供一个明确的目的地名称。", 422)
    return name


def _minutes(seconds: int) -> int:
    return max(1, ceil(seconds / 60))


def _with_drive(route: Navigation, drive: amap.Drive) -> Navigation:
    return route.model_copy(update={
        "source": "amap", "distance_km": round(drive.distance / 1000, 1),
        "eta_minutes": _minutes(drive.duration), "duration_seconds": drive.duration,
        "polyline": drive.line, "steps": drive.steps,
    })


def _simulated_route(route: Navigation) -> Navigation:
    start = route.origin.location if route.origin else None
    end = route.destination.location if route.destination else None
    if start is None or end is None:
        return route
    if start == end:
        return route
    stops = [start, *(stop.location for stop in route.waypoints if stop.location), end]
    line = [start]
    steps = []
    if start == OFFICE.location and end == HONGQIAO.location and not route.waypoints:
        line = HONGQIAO_DEMO
        steps = [DriveStep(instruction=instruction, start_index=index) for index, instruction in (
            (0, "驶出于田大厦，前方转向"), (2, "沿汽车城方向行驶"), (6, "提前并入右侧车道"),
            (9, "通过隧道模拟路段"), (12, "驶向虹桥枢纽"), (14, "前方到达上海虹桥站"),
        )]
    else:
        for first, last in zip(stops, stops[1:]):
            dx, dy = last[0] - first[0], last[1] - first[1]
            points = [(first[0] + dx * .10, first[1] + dy * .32),
                      (first[0] + dx * .32, first[1] + dy * .47),
                      (first[0] + dx * .63, first[1] + dy * .47),
                      (first[0] + dx * .92, first[1] + dy * .85), last]
            for instruction, point in zip(("沿当前道路行驶", "前方路口转向", "保持当前车道", "直行", "驶向下一站"), points):
                if point != line[-1]:
                    steps.append(DriveStep(instruction=instruction, start_index=len(line) - 1))
                    line.append(point)
    distance = sum(amap.distance_m(a, b) for a, b in zip(line, line[1:]))
    return route.model_copy(update={"polyline": line, "distance_km": round(distance / 1000, 1),
                                    "steps": steps, "duration_seconds": route.eta_minutes * 60
                                    if route.eta_minutes is not None else None})


def start_route(previous: Navigation, name: str, *, online: bool = False) -> Navigation:
    name = _destination(name)
    known = DESTINATIONS.get(name)
    if online and config.AMAP_WEB_KEY:
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                origin_result = pool.submit(amap.geocode, GEO_ADDRESSES["于田大厦"])
                target_result = pool.submit(amap.geocode, GEO_ADDRESSES.get(name, name))
                origin = origin_result.result() or OFFICE
                target = target_result.result()
            if not target or not target.location or not origin.location:
                if not known:
                    raise V2Error("destination_not_found", "高德未找到该目的地，请提供更具体的地点或地址。", 404)
                raise amap.AmapUnavailable()
            if amap.distance_m(origin.location, target.location) < 80:
                origin = (amap.geocode(GEO_ADDRESSES["旭辉"]) or ORIGIN).model_copy(update={"name": ORIGIN.name})
            else:
                origin = origin.model_copy(update={"name": OFFICE.name})
            if known:
                landmark, _ = known
                target = target.model_copy(update={"id": landmark.id, "name": landmark.name})
            route = Navigation(status="active", origin=origin, destination=target, revision=previous.revision + 1)
            return _with_drive(route, amap.drive(origin.location, target.location))
        except amap.AmapNoRoute as exc:
            if not known:
                raise V2Error("route_not_found", "高德未找到可用驾车路线，请核对目的地或提供更具体的地址。", 404) from exc
        except amap.AmapUnavailable as exc:
            if not known:
                raise V2Error("amap_route_unavailable", "高德路线服务暂不可用，原路线已保留，请稍后重试。", 503) from exc
    if not known:
        raise V2Error("demo_destination_only", "当前模式仅支持预置地点，请联网后提供明确名称。", 422)
    destination, eta = known
    # Keep persisted city-wide legacy fixtures deterministic, including their ETA.
    origin = OFFICE if destination.id in {ORIGIN.id, HONGQIAO.id} else ORIGIN
    return _simulated_route(Navigation(status="active", origin=origin, destination=destination,
                                       eta_minutes=eta, revision=previous.revision + 1))


def _active_route(route: Navigation) -> None:
    if route.status != "active" or route.destination is None:
        raise V2Error("no_active_route", "请先建立导航路线。")


def _sim_candidates(keyword: str, category: str | None) -> list[Candidate]:
    labels = LABELS.get(category) or [
        f"汽车城站 · {keyword}（模拟）", f"嘉亭荟 · {keyword}（模拟）", f"安亭老街 · {keyword}（模拟）",
    ]
    locations = LOCATIONS.get(category, LOCATIONS["restaurant"])
    distances = {"coffee": (1.2, 2.1, 2.8), "charging": (1.8, 2.6, 3.8)}.get(category, (1.3, 2.2, 2.9))
    detours = CHARGING_DETOURS if category == "charging" else DEFAULT_DETOURS
    kind = {"charging": "charge", "restaurant": "food"}.get(category, category)
    prefix = kind or "sim_" + sha256(keyword.encode()).hexdigest()[:12]
    return [Candidate(id=f"{prefix}_{n + 1}", name=label, location=locations[n],
                      distance_km=distances[n], detour_minutes=detours[n],
                      parking=None if category == "charging" else PARKING[n])
            for n, label in enumerate(labels)]


def _real_candidates(route: Navigation, keyword: str, prefer: bool) -> list[Candidate]:
    origin = route.origin.location if route.origin else OFFICE.location
    destination = route.destination.location if route.destination else None
    if not origin:
        return []
    visited = {point.id for point in route.waypoints}
    points = [point for point in amap.around(route.polyline or [origin], keyword)
              if point.id not in visited and point.location is not None][:4]
    stops = [stop.location for stop in route.waypoints if stop.location is not None]

    def evaluate(point: Point) -> Candidate | amap.AmapUnavailable | None:
        try:
            from_origin = amap.drive(origin, point.location)
            if destination and route.duration_seconds is not None and route.source == "amap":
                detour = amap.drive(origin, destination, [*stops, point.location])
                extra = max(0, ceil((detour.duration - route.duration_seconds) / 60))
            else:
                extra = _minutes(from_origin.duration)
            parking = "附近有停车场" if prefer and amap.nearby_parking(point.location) else None
            return Candidate(**point.model_dump(), parking=parking, distance_km=round(from_origin.distance / 1000, 1),
                             detour_minutes=extra, travel_minutes=_minutes(from_origin.duration))
        except amap.AmapNoRoute:
            return None
        except amap.AmapUnavailable as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(evaluate, points))
    candidates = [item for item in results if isinstance(item, Candidate)]
    if not candidates and any(isinstance(item, amap.AmapUnavailable) for item in results):
        raise amap.AmapUnavailable()
    return candidates


def search_route(route: Navigation, category: str | None, *, keyword: str | None = None,
                 prefer_parking: bool = False, online: bool = False, nearby: bool = False) -> CandidateBatch:
    if not nearby:
        _active_route(route)
    keyword = keyword or KEYWORDS.get(category, "餐厅")
    live_route = route if route.status == "active" else Navigation(origin=OFFICE)
    if online and config.AMAP_WEB_KEY:
        source = "amap"
        try:
            items = _real_candidates(live_route, keyword, prefer_parking)
        except amap.AmapUnavailable as exc:
            raise V2Error("amap_search_unavailable", "高德找店服务暂不可用，原路线已保留，请稍后重试。", 503) from exc
    else:
        source = "simulation"
        items = _sim_candidates(keyword, category)
    visited = {point.id for point in route.waypoints}
    available = [point for point in items if point.id not in visited and point.id != getattr(route.destination, "id", None)]
    if not available:
        message = "高德未找到可用候选，请换个名称或类别。" if source == "amap" else "当前路线没有更多候选地点。"
        raise V2Error("no_candidates", message, 404)
    if prefer_parking:
        available = [point.model_copy(update={"matches_parking_preference": point.parking in PARKING_PRIORITY})
                     for point in sorted(available, key=lambda point: PARKING_PRIORITY.get(point.parking, 3))]
    return CandidateBatch(id=uuid4().hex, route_revision=route.revision, items=available, source=source)


def _eta_with_waypoint(route: Navigation, candidate: Candidate) -> int:
    if route.eta_minutes is None:
        raise V2Error("route_update_failed", "未能计算新路线，原路线已保留。")
    return route.eta_minutes + candidate.detour_minutes


def add_waypoint(route: Navigation, action: Action, batch_id: str | None, *, online: bool = False) -> Navigation:
    _active_route(route)
    batch = route.candidates
    if batch is None or batch.route_revision != route.revision or (batch_id is not None and batch.id != batch_id):
        raise V2Error("stale_candidates", "当前候选已失效，请重新查找。")
    ordinal = action.params.get("ordinal")
    if ordinal is not None:
        if not 1 <= ordinal <= len(batch.items):
            raise V2Error("invalid_candidate", "该序号未出现在候选列表。", 422)
        candidate = batch.items[ordinal - 1]
    else:
        candidate = next((item for item in batch.items if item.name == action.params.get("name")), None)
        if candidate is None:
            raise V2Error("invalid_candidate", "该地点未出现在候选列表。", 422)
    waypoints = [*route.waypoints, Point(id=candidate.id, name=candidate.name, location=candidate.location,
                                         address=candidate.address)]
    updated = route.model_copy(update={"waypoints": waypoints, "revision": route.revision + 1, "candidates": None})
    if route.source == "amap":
        if not online or not config.AMAP_WEB_KEY or batch.source != "amap":
            raise V2Error("route_update_failed", "暂无法重新规划高德路线，原路线已保留。")
        return _replan_live_route(updated)
    detours = {**route.simulated_detours, candidate.id: candidate.detour_minutes}
    return _simulated_route(updated.model_copy(update={
        "eta_minutes": _eta_with_waypoint(route, candidate), "simulated_detours": detours,
    }))


def _replan_live_route(route: Navigation) -> Navigation:
    origin = route.origin.location if route.origin else None
    destination = route.destination.location if route.destination else None
    stops = [point.location for point in route.waypoints if point.location]
    if not origin or not destination or len(stops) != len(route.waypoints):
        raise V2Error("route_update_failed", "路线缺少坐标，原路线已保留。")
    try:
        return _with_drive(route, amap.drive(origin, destination, stops))
    except amap.AmapUnavailable as exc:
        raise V2Error("route_update_failed", "高德重新算路暂不可用，原路线已保留。") from exc


def remove_waypoint(route: Navigation, action: Action, *, online: bool) -> tuple[Navigation, Point]:
    _active_route(route)
    if not route.waypoints:
        raise V2Error("invalid_waypoint", "当前路线没有可移除的途经点。")
    ordinal = action.params.get("ordinal")
    if ordinal is None:
        name = normalize("NFKC", action.params["name"]).casefold()
        names = [normalize("NFKC", point.name).casefold() for point in route.waypoints]
        matches = [i for i, label in enumerate(names, 1) if label == name]
        if not matches and name:
            matches = [i for i, label in enumerate(names, 1) if name in label]
        if len(matches) != 1:
            raise V2Error("waypoint_required", "请说要移除第几个途经点，或提供唯一的途经点名称。")
        ordinal, = matches
    if not 1 <= ordinal <= len(route.waypoints):
        raise V2Error("invalid_waypoint", f"当前有 {len(route.waypoints)} 个途经点，请按途经点序号选择。")
    index = ordinal - 1
    point = route.waypoints[index]
    updated = route.model_copy(update={
        "waypoints": route.waypoints[:index] + route.waypoints[index + 1:],
        "revision": route.revision + 1, "candidates": None,
    })
    if route.source == "amap":
        if not online or not config.AMAP_WEB_KEY:
            raise V2Error("route_update_failed", "暂无法重新规划高德路线，原路线已保留。")
        return _replan_live_route(updated), point
    detours = route.simulated_detours.copy()
    detour = detours.pop(point.id, None)
    if detour is None:
        # Older simulated trips stored fixture IDs without the detour value.
        match = re.fullmatch(r"(charge|coffee|food|sim_[0-9a-f]{12})_([1-3])", point.id)
        if match:
            values = CHARGING_DETOURS if match[1] == "charge" else DEFAULT_DETOURS
            detour = values[int(match[2]) - 1]
    eta = max(1, route.eta_minutes - detour) if route.eta_minutes is not None and detour is not None else None
    updated = updated.model_copy(update={"eta_minutes": eta, "simulated_detours": detours})
    return _simulated_route(updated), point


def waypoint_feedback(before: Navigation, after: Navigation) -> str:
    details = [f"已将{after.waypoints[-1].name}加入途经点"]
    if after.eta_minutes is not None:
        if before.eta_minutes is not None:
            change = after.eta_minutes - before.eta_minutes
            if change > 0:
                details.append(f"预计多绕行 {change} 分钟")
            elif change < 0:
                details.append(f"重新规划后预计缩短 {-change} 分钟")
            else:
                details.append("预计用时不变")
        details.append(f"当前总预计 {after.eta_minutes} 分钟")
    if after.destination:
        details.append(f"终点仍是{after.destination.name}")
    return "，".join(details) + "。"
