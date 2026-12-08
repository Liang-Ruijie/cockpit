import httpx
import pytest

from app.core import config
from app.services import amap, model_client


def command(client, text, **options):
    return client.post("/api/v2/runs", json={"user_input": text, **options}).raise_for_status().json()


def test_amap_geocode_driving_and_keyword_search(client, monkeypatch):
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "backend-test-key")
    queries = []

    def response(request):
        params = request.url.params
        assert params["key"] == "backend-test-key"
        path = request.url.path
        queries.append((path, params))
        if path.endswith("/geo"):
            location = "121.169300,31.283100" if "111" in params["address"] else "121.328000,31.194800"
            data = {"geocodes": [{"location": location}]}
        elif path.endswith("/driving"):
            origin, destination = params["origin"], params["destination"]
            distance = "30000" if destination.startswith("121.328") else "4600"
            seconds = "2100" if params.get("waypoints") else "1800" if distance == "30000" else "420"
            data = {"route": {"paths": [{"distance": distance, "cost": {"duration": seconds}, "steps": [
                {"instruction": "向东驶入博园路", "polyline": f"{origin};{destination}"},
            ]}]}}
        elif params.get("types"):
            data = {"pois": [{"name": "公共停车场", "typecode": "150904"}]}
        else:
            assert params["keywords"] == "螺蛳粉"
            data = {"pois": [{"id": "poi-1", "name": "螺蛳粉店", "location": "121.205,31.249", "address": "博园路"}]}
        return httpx.Response(200, json={"status": "1", **data})

    with httpx.Client(transport=httpx.MockTransport(response)) as transport:
        monkeypatch.setattr(amap, "HTTP", transport)
        route = command(client, "导航去上海虹桥站")["cards"][0]["navigation"]
        assert route["source"] == "amap"
        assert route["origin"]["name"] == "于田大厦"
        assert route["distance_km"] == 30
        assert route["eta_minutes"] == 30
        assert route["steps"][0]["instruction"] == "向东驶入博园路"
        command(client, "记住我喜欢好停车的店")
        result = command(client, "把后排调到24度，顺路找家螺蛳粉", role="rear_passenger")
        assert result["tasks"][0]["evidence_status"] == "verified"
        batch = result["cards"][0]["navigation"]["candidates"]
        assert batch["source"] == "amap"
        [item] = batch["items"]
        assert item["matches_parking_preference"]
        assert item["address"] == "博园路"
        assert item["distance_km"] == 4.6
        assert item["detour_minutes"] == 5
        route = command(client, "选第1家", candidate_batch_id=batch["id"])["cards"][0]["navigation"]
        assert route["eta_minutes"] == 35
        assert route["waypoints"][0]["id"] == "poi-1"
        assert any(path.endswith("/around") for path, _ in queries)

        offline = command(client, "取消螺蛳粉店", role="rear_passenger", network_off=True)
        assert offline["tasks"][0]["error_code"] == "route_update_failed"
        assert client.get("/api/v2/state").json()["navigation"] == route

        removed = command(client, "取消螺蛳粉店", role="rear_passenger")
        assert removed["tasks"][0]["status"] == "success"
        route = removed["cards"][0]["navigation"]
        assert route["eta_minutes"] == 30
        assert route["destination"]["name"] == "上海虹桥站"
        assert route["waypoints"] == []
        path, params = queries[-1]
        assert path.endswith("/driving")
        assert not params.get("waypoints")


def test_provider_failure_and_offline_do_not_overwrite_route(client, monkeypatch):
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "backend-test-key")
    calls = []

    def unavailable(request):
        calls.append(request.url.path)
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(unavailable)) as transport:
        monkeypatch.setattr(amap, "HTTP", transport)
        route = command(client, "导航去上海虹桥站")["cards"][0]["navigation"]
        assert route["source"] == "simulation"
        assert len(route["polyline"]) > 2
        assert route["distance_km"] > 20
        calls.clear()
        result = command(client, "把前排空调调到22度，顺路找家川菜", network_off=True)
        assert result["tasks"][0]["evidence_status"] == "verified"
        assert result["tasks"][1]["error_code"] == "network_unavailable"
        candidates = result["cards"][0]["navigation"]["candidates"]
        assert candidates["source"] == "simulation"
        assert "川菜" in candidates["items"][0]["name"]
        assert not calls
        assert client.get("/api/v2/state").json()["navigation"] == route
        rejected = command(client, "选第1家", candidate_batch_id=candidates["id"], network_off=True)
        assert rejected["tasks"][0]["error_code"] == "stale_candidates"


def test_cloud_can_extract_arbitrary_keyword_without_amap_key(client, monkeypatch):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")

    class Planner:
        def plan_v2_intent(self, *_args):
            return {"tasks": [{"intent": "nav.search_along_route", "params": {"keyword": "螺蛳粉"}}]}

    monkeypatch.setattr(model_client, "get_model_client", Planner)
    command(client, "导航去旭辉")
    result = command(client, "推荐一下哪里能吃上螺蛳粉")
    assert result["tasks"][0]["status"] == "success"
    assert "螺蛳粉" in result["cards"][0]["navigation"]["candidates"]["items"][0]["name"]


def test_public_map_config_does_not_expose_secrets(client, monkeypatch):
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "never-public")
    monkeypatch.setattr(config, "AMAP_JS_KEY", "public-js-key")
    monkeypatch.setattr(config, "AMAP_JS_SECRET", "never-public")
    response = client.get("/api/v2/config")
    assert response.json() == {"map": {"enabled": True, "key": "public-js-key", "service_host": "/_AMapService"}}
    assert "never-public" not in response.text
    assert client.get("/_AMapService/v3/place/around").status_code == 404


def test_navigation_and_weather_use_city_limited_poi_after_geocoding_miss(client, monkeypatch):
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "test-key")
    fallback_queries = []

    def response(request):
        path, params = request.url.path, request.url.params
        if path == "/v3/geocode/geo":
            if "111" in params["address"]:
                data = {"geocodes": [{"location": "121.1693,31.2831"}]}
            else:
                assert params["address"] == "上海虹桥站"
                # A match for the administrative area alone is not a match for the station.
                data = {"geocodes": [{"level": "区县", "formatted_address": "上海市闵行区",
                                      "location": "121.37,31.11", "adcode": "310112"}]}
        elif path == "/v3/place/text":
            assert params["keywords"] == "上海虹桥站"
            assert params["city"] == "上海" and params["citylimit"] == "true"
            fallback_queries.append(path)
            data = {"pois": [
                {"id": "parking", "name": "上海虹桥站停车场", "location": "121.34,31.2", "adcode": "310112"},
                {"id": "station", "name": "上海虹桥站", "location": "121.3278,31.1948", "adcode": "310112"},
            ]}
        elif path.endswith("/driving"):
            assert params["destination"] == "121.327800,31.194800"
            data = {"route": {"paths": [{"distance": "28000", "cost": {"duration": "1800"}, "steps": [
                {"polyline": f'{params["origin"]};{params["destination"]}'},
            ]}]}}
        else:
            assert path == "/v3/weather/weatherInfo" and params["city"] == "310112"
            data = {"lives": [{"weather": "小雨", "temperature": "11", "reporttime": "2026-12-05 12:00:00"}]}
        return httpx.Response(200, json={"status": "1", **data})

    with httpx.Client(transport=httpx.MockTransport(response)) as transport:
        monkeypatch.setattr(amap, "HTTP", transport)
        route = command(client, "导航去那个虹桥站")["cards"][0]["navigation"]
        assert route["source"] == "amap"
        assert route["destination"]["location"] == [121.3278, 31.1948]
        [weather] = command(client, "查下那个虹桥站的天气")["tasks"]
        assert weather["execution_source"] == "amap_weather"
        assert weather["data"]["weather"]["adcode"] == "310112"
    assert len(fallback_queries) == 2


def test_empty_geocodes_and_empty_city_search_do_not_invent_location(monkeypatch):
    calls = []

    def get(path, **params):
        calls.append(path)
        return {"geocodes": []} if path.endswith("/geo") else {"pois": []}

    monkeypatch.setattr(amap, "get", get)
    assert amap.geocode("某个无效地点") is None
    assert calls == ["/v3/geocode/geo", "/v3/place/text"]


@pytest.mark.parametrize(("failure", "error"), [
    ("empty_location", "destination_not_found"),
    ("empty_route", "route_not_found"),
    ("timeout", "amap_route_unavailable"),
    ("503", "amap_route_unavailable"),
])
def test_unknown_destination_requires_usable_provider_data(client, monkeypatch, failure, error):
    command(client, "导航去上海虹桥站")
    before = client.get("/api/v2/state").json()["navigation"]
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "test-key")

    def response(request):
        path = request.url.path
        if path.endswith("/geo"):
            office = "111" in request.url.params["address"]
            coords = "121.1693,31.2831" if office else "121.44,31.21"
            results = [] if failure == "empty_location" and not office else [{"location": coords}]
            return httpx.Response(200, json={"status": "1", "geocodes": results})
        if path.endswith("/text"):
            return httpx.Response(200, json={"status": "1", "pois": []})
        assert path.endswith("/driving")
        if failure == "timeout":
            raise httpx.ReadTimeout("simulated timeout", request=request)
        if failure == "503":
            return httpx.Response(503)
        return httpx.Response(200, json={"status": "1", "route": {"paths": []}})

    with httpx.Client(transport=httpx.MockTransport(response)) as transport:
        monkeypatch.setattr(amap, "HTTP", transport)
        run = command(client, "导航去徐汇公园")
    [task] = run["tasks"]
    assert task["error_code"] == error and task["data"] is None
    assert run["cards"] == []
    assert client.get("/api/v2/state").json()["navigation"] == before


@pytest.mark.parametrize(("failure", "error"), [
    ("empty", "no_candidates"),
    ("503", "amap_search_unavailable"),
    ("drive_unavailable", "amap_search_unavailable"),
])
def test_live_search_failure_preserves_existing_route_and_candidate_batch(client, monkeypatch, failure, error):
    command(client, "导航去上海虹桥站")
    batch = command(client, "顺路找家咖啡店")["cards"][0]["navigation"]["candidates"]
    assert batch["source"] == "simulation"
    before = client.get("/api/v2/state").json()["navigation"]
    monkeypatch.setattr(config, "AMAP_WEB_KEY", "test-key")

    def response(request):
        if request.url.path.endswith("/driving") or failure == "503":
            return httpx.Response(503)
        assert request.url.path.endswith("/around")
        pois = [{"id": "new", "name": "沙县小吃", "location": "121.2,31.24"}] if failure == "drive_unavailable" else []
        return httpx.Response(200, json={"status": "1", "pois": pois})

    with httpx.Client(transport=httpx.MockTransport(response)) as transport:
        monkeypatch.setattr(amap, "HTTP", transport)
        run = command(client, "顺路找家沙县小吃")
    [task] = run["tasks"]
    assert task["error_code"] == error and task["data"] is None
    assert run["cards"] == []
    assert client.get("/api/v2/state").json()["navigation"] == before
