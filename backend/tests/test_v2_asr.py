from fastapi.testclient import TestClient

from app.core import config
from app.main import app
from app.services import model_client


def test_asr_rejects_when_network_off() -> None:
    client = TestClient(app)
    resp = client.post("/api/v2/asr?network_off=true", content=b"RIFF" + b"\x00" * 100)
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "network_unavailable"


def test_asr_rejects_empty_audio() -> None:
    client = TestClient(app)
    resp = client.post("/api/v2/asr", content=b"short")
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_audio"


def test_asr_requires_cloud_key(monkeypatch) -> None:
    monkeypatch.setattr(config, "MODEL_PROVIDER", "mock")
    monkeypatch.setattr(config, "MODEL_API_KEY", "")
    client = TestClient(app)
    resp = client.post("/api/v2/asr", content=b"RIFF" + b"\x00" * 100)
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "missing_key"


def test_asr_forwards_to_deepseek(monkeypatch) -> None:
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "MODEL_API_KEY", "test-key")
    monkeypatch.setattr(config, "MODEL_BASE_URL", "https://api.deepseek.com")
    captured: dict = {}

    class FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"request_id": "req-1", "text": "导航去武汉园博园", "duration_ms": 1500}

    def fake_post(url: str, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        captured["files"] = kwargs.get("files")
        return FakeResp()

    monkeypatch.setattr(model_client, "_post", fake_post)
    client = TestClient(app)
    resp = client.post("/api/v2/asr", content=b"RIFF" + b"\x00" * 100, headers={"Content-Type": "audio/wav"})
    assert resp.status_code == 200
    assert resp.json() == {"text": "导航去武汉园博园", "duration_ms": 1500}
    assert captured["url"] == "https://api.deepseek.com/v1/tools/asr"
    assert captured["headers"]["Authorization"] == "Bearer test-key"


def test_asr_degree_symbol_runs_through_vehicle_fast_path(client) -> None:
    run = client.post("/api/v2/runs", json={
        "user_input": "把后排空调调到24°。",
        "role": "rear_passenger",
    }).raise_for_status().json()
    task, = run["tasks"]
    assert task["route"] == "edge_fast_path"
    assert task["evidence"]["after"] == {"climate.rear": 24}
