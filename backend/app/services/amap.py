"""Amap Web Service. Coordinates stay in GCJ-02 from geocoding to rendering."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import atan2, cos, radians, sin, sqrt
import re

import httpx

from ..core import config
from ..schemas.v2 import Coordinate, DriveStep, Point

BASE_URL = "https://restapi.amap.com"
HTTP = httpx.Client(timeout=httpx.Timeout(3.5, connect=1.8), limits=httpx.Limits(max_connections=8))


class AmapUnavailable(Exception):
    """No usable data was received from Amap."""

    def __init__(self, code: str | None = None):
        self.code = code
        super().__init__(code or "AMAP_UNAVAILABLE")


class AmapNoRoute(AmapUnavailable):
    """Amap responded successfully without a driving route."""


@dataclass(frozen=True)
class Drive:
    distance: int
    duration: int
    line: list[Coordinate]
    steps: list[DriveStep]


def get(path: str, **params) -> dict:
    from time import sleep
    for attempt in range(2):
        try:
            request_params = {"key": config.AMAP_WEB_KEY, **params}
            try:
                response = HTTP.get(BASE_URL + path, params=request_params)
            except (httpx.ConnectTimeout, httpx.ConnectError):
                # Retry only transient connection failures on this read-only request.
                response = HTTP.get(BASE_URL + path, params=request_params)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AmapUnavailable() from exc
        if isinstance(data, dict) and str(data.get("status")) == "1":
            return data
        code = str(data.get("infocode", "")) if isinstance(data, dict) else ""
        if attempt == 0 and code in {"10019", "10020", "10021"}:
            sleep(0.35)
            continue
        raise AmapUnavailable(code if re.fullmatch(r"\d{5}", code) else None)
    raise AmapUnavailable()


def location(raw: object) -> Coordinate | None:
    if isinstance(raw, str):
        try:
            lng, lat = map(float, raw.split(","))
            if 73 <= lng <= 135 and 18 <= lat <= 54:
                return lng, lat
        except ValueError:
            pass
    return None


def _arg(point: Coordinate) -> str:
    return f"{point[0]:.6f},{point[1]:.6f}"


def distance_m(a: Coordinate, b: Coordinate) -> float:
    lat1, lat2 = radians(a[1]), radians(b[1])
    delta = radians(b[0] - a[0])
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin(delta / 2) ** 2
    return 12_742_000 * atan2(sqrt(h), sqrt(max(0, 1 - h)))


def _point(name: str, raw: dict) -> Point | None:
    coord = location(raw.get("location"))
    if coord is None:
        return None
    address = raw.get("formatted_address") or raw.get("address")
    return Point(id=str(raw.get("id") or name), name=name, location=coord,
                 address=address if isinstance(address, str) else None)


def _objects(data: dict, key: str) -> list[dict]:
    values = data.get(key)
    return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []


_LOCAL_CITY = "上海"
_AREA_LEVELS = ("国家", "省", "市", "区县", "乡镇", "村庄", "热点商圈")


def _geocoded_places(name: str, *, city: str | None = None) -> list[dict]:
    options = {"city": city} if city else {}
    data = get("/v3/geocode/geo", address=name, **options)
    return [item for item in _objects(data, "geocodes")
            if item.get("level") not in _AREA_LEVELS
            or name in str(item.get("formatted_address", ""))]


def _keyword_places(name: str, city: str) -> list[dict]:
    data = get("/v3/place/text", keywords=name, city=city, citylimit="true", offset=5)
    pois = _objects(data, "pois")
    return sorted(pois, key=lambda item: item.get("name") != name)


def geocode(name: str, *, city: str = _LOCAL_CITY) -> Point | None:
    for item in _geocoded_places(name, city=city):
        if (point := _point(name, item)) is not None:
            return point
    for item in _keyword_places(name, city):
        if (point := _point(str(item.get("name") or name), item)) is not None:
            return point
    return None


def _area_code(places: list[dict]) -> str | None:
    return next((code for item in places
                 if isinstance(code := item.get("adcode"), str) and re.fullmatch(r"\d{6}", code)), None)


def live_weather(place: str) -> dict:
    adcode = _area_code(_geocoded_places(place))
    if not adcode:
        adcode = _area_code(_keyword_places(place, _LOCAL_CITY))
    if not adcode:
        raise AmapUnavailable()
    observations = _objects(get("/v3/weather/weatherInfo", city=adcode, extensions="base"), "lives")
    for item in observations:
        condition, report_time = item.get("weather"), item.get("reporttime")
        if not (isinstance(condition, str) and condition.strip() and isinstance(report_time, str) and report_time):
            continue
        try:
            temperature = int(item["temperature"])
        except (KeyError, TypeError, ValueError):
            continue
        district = item.get("city")
        return {"condition": condition, "temperature_c": temperature, "report_time": report_time,
                "adcode": adcode, "district": district if isinstance(district, str) else None}
    raise AmapUnavailable()


def drive(origin: Coordinate, destination: Coordinate, stops: list[Coordinate] | None = None) -> Drive:
    params = {"origin": _arg(origin), "destination": _arg(destination), "show_fields": "cost,polyline,navi",
              "strategy": "38"}
    if stops:
        params["waypoints"] = ";".join(map(_arg, stops))
    data = get("/v5/direction/driving", **params)
    try:
        paths = data["route"]["paths"]
        if paths == []:
            raise AmapNoRoute()
        path = paths[0]
        distance, duration = int(path["distance"]), int(path["cost"]["duration"])
        line: list[Coordinate] = []
        steps = []
        for step in path.get("steps") or []:
            coords = [coord for raw in str(step.get("polyline") or "").split(";")
                      if (coord := location(raw)) is not None]
            if not coords:
                continue
            start = max(0, len(line) - 1) if line and line[-1] == coords[0] else len(line)
            instruction = step.get("instruction")
            if isinstance(instruction, str) and instruction.strip():
                steps.append(DriveStep(instruction=instruction, start_index=start))
            line.extend(coords[1:] if start < len(line) else coords)
        if len(line) < 2 or distance < 0 or duration < 0:
            raise ValueError
        return Drive(distance, duration, line, steps)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise AmapUnavailable() from exc


def _anchors(line: list[Coordinate]) -> list[Coordinate]:
    distances = [0.0]
    for first, last in zip(line, line[1:]):
        distances.append(distances[-1] + distance_m(first, last))
    targets = [distances[-1] * fraction for fraction in (0.15, 0.5, 0.85)]
    indices = {min(range(len(line)), key=lambda i: abs(distances[i] - target)) for target in targets}
    return [line[i] for i in sorted(indices)]


def around(line: list[Coordinate], keyword: str) -> list[Point]:
    if not line:
        return []
    anchors = _anchors(line)

    def search(anchor: Coordinate) -> list[dict] | None:
        try:
            data = get("/v3/place/around", location=_arg(anchor), keywords=keyword, city="上海",
                       radius=min(5000, 1800 + int(distance_m(line[0], line[-1]) / 10)), offset=8)
            return _objects(data, "pois")
        except AmapUnavailable:
            return None

    with ThreadPoolExecutor(max_workers=min(5, len(anchors))) as pool:
        responses = list(pool.map(search, anchors))
    points: dict[str, Point] = {}
    for response in responses:
        for item in response or []:
            if not isinstance(item, dict) or not item.get("id") or not isinstance(item.get("name"), str):
                continue
            if (point := _point(item["name"], item)) is not None:
                points.setdefault(point.id, point)
    if not points and any(response is None for response in responses):
        raise AmapUnavailable()
    anchors_for_rank = line[::max(1, len(line) // 350)]
    return sorted(points.values(), key=lambda p: min(distance_m(p.location, anchor) for anchor in anchors_for_rank))


def nearby_parking(coord: Coordinate) -> bool:
    try:
        result = get("/v3/place/around", location=_arg(coord), types="150900", radius=220, offset=4)
    except AmapUnavailable:
        return False
    return any(str(poi.get("typecode", "")).startswith("1509") for poi in _objects(result, "pois"))
