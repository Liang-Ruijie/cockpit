from io import BytesIO
import wave

import httpx
import pytest

from app.core import config
from app.services import model_client


def test_tts_forwards_expected_contract_and_returns_wav(client, monkeypatch):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "MODEL_API_KEY", "test-key")
    monkeypatch.setattr(config, "MODEL_BASE_URL", "https://api.deepseek.com/v1/")
    buffer = BytesIO()
    with wave.open(buffer, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\x00\x00" * 200)
    audio = buffer.getvalue()

    def post(url, **kwargs):
        assert url == "https://api.deepseek.com/v1/tools/tts"
        assert kwargs["headers"]["Authorization"] == "Bearer test-key"
        assert kwargs["json"] == {
            "text": "后排已调到24度。", "voice_id": "stella", "format": "wav", "filter_markdown": True,
        }
        return httpx.Response(200, content=audio, request=httpx.Request("POST", url))

    monkeypatch.setattr(model_client, "_post", post)
    response = client.post("/api/v2/tts", json={"text": " 后排已调到24度。 "})
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["cache-control"] == "no-store"
    assert response.content == audio


@pytest.mark.parametrize(("body", "status", "code"), [
    ({"text": "已有结果", "network_off": True}, 503, "network_unavailable"),
    ({"text": "已有结果"}, 503, "missing_key"),
    ({"text": " "}, 422, None),
])
def test_tts_rejects_locally_without_provider_call(client, monkeypatch, body, status, code):
    monkeypatch.setattr(config, "MODEL_API_KEY", "")
    monkeypatch.setattr(model_client, "_post", lambda *args, **kwargs: pytest.fail("Called provider"))
    response = client.post("/api/v2/tts", json=body)
    assert response.status_code == status
    if code:
        assert response.json()["error"]["code"] == code


@pytest.mark.parametrize(("upstream_status", "code"), [(200, "invalid_audio"), (429, "http_429")])
def test_tts_rejects_invalid_audio_or_provider_error(client, monkeypatch, upstream_status, code):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "MODEL_API_KEY", "test-key")

    def post(url, **kwargs):
        return httpx.Response(upstream_status, json={"error": "upstream"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(model_client, "_post", post)
    monkeypatch.setattr(model_client, "sleep", lambda _: None)
    response = client.post("/api/v2/tts", json={"text": "已有结果"})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == code


def test_planner_asr_and_tts_share_the_transport_with_per_call_timeouts(monkeypatch):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "MODEL_API_KEY", "test-key")
    monkeypatch.setattr(config, "MODEL_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setattr(config, "MODEL_TIMEOUT", 12)
    calls = []
    audio = b"RIFF" + b"\0" * 4 + b"WAVE" + b"\0" * 48

    def respond(request):
        calls.append((request.url.path, request.extensions["timeout"]["read"]))
        if request.url.path == "/chat/completions":
            return httpx.Response(200, json={"choices": [{"message": {"content": "[]"}}]})
        if request.url.path.endswith("/asr"):
            return httpx.Response(200, json={"text": "调到24度", "duration_ms": 1500})
        return httpx.Response(200, content=audio)

    with httpx.Client(transport=httpx.MockTransport(respond)) as shared:
        monkeypatch.setattr(model_client, "_HTTP_CLIENT", shared)
        planner = model_client.CloudModelClient("test-key", "test-model", config.MODEL_BASE_URL, timeout=7)
        assert planner.plan_v2_intent("好冷啊", "driver", {1: "好冷啊"})["tasks"] == []
        assert model_client.transcribe_audio(audio)["text"] == "调到24度"
        assert model_client.synthesize_speech("已调到24度") == audio

    assert calls == [("/chat/completions", 7), ("/v1/tools/asr", 12), ("/v1/tools/tts", 12)]


@pytest.mark.parametrize("failure", [429, 503, httpx.ReadTimeout])
def test_tts_retries_transient_errors_before_using_valid_wav(monkeypatch, caplog, failure):
    audio = b"RIFF" + bytes(4) + b"WAVE" + bytes(80)
    attempts = []
    delays = []

    def post(url, **kwargs):
        attempts.append(url)
        request = httpx.Request("POST", url)
        if len(attempts) == 3:
            return httpx.Response(200, content=audio, request=request)
        if isinstance(failure, int):
            return httpx.Response(failure, request=request, text="never log provider response body")
        raise failure("timeout details", request=request)

    monkeypatch.setattr(model_client, "_post", post)
    monkeypatch.setattr(model_client, "sleep", delays.append)
    assert model_client._request_speech("https://example.test/tts", "private speech text", "stella") == audio
    assert len(attempts) == 3
    assert delays == [0.3, 0.8]
    assert ("HTTP " + str(failure) if isinstance(failure, int) else "ReadTimeout") in caplog.text
    assert "private speech text" not in caplog.text
    assert "never log provider response body" not in caplog.text


@pytest.mark.parametrize(("status", "headers", "delays"), [
    (402, {}, []),
    (429, {}, [0.3, 0.8]),
    (429, {"Retry-After": "5"}, []),
    (503, {}, [0.3, 0.8]),
])
def test_tts_stops_at_retry_limit_or_provider_cooldown(monkeypatch, status, headers, delays):
    calls = []
    sleeps = []

    def post(url, **kwargs):
        calls.append(url)
        return httpx.Response(status, request=httpx.Request("POST", url), headers=headers)

    monkeypatch.setattr(model_client, "_post", post)
    monkeypatch.setattr(model_client, "sleep", sleeps.append)
    with pytest.raises(model_client.ModelCallError, match="云端语音播报暂不可用") as exc:
        model_client._request_speech("https://example.test/tts", "播报", "stella")
    assert exc.value.code == f"http_{status}"
    assert sleeps == delays
    assert len(calls) == len(delays) + 1


@pytest.mark.parametrize("warmup_error", [None, "http_429", "http_402"])
def test_tts_warmup_serially_spaces_requests_and_stops_on_provider_rejection(monkeypatch, warmup_error):
    events = []

    def warm(text):
        events.append(text)
        if text == "第二句" and warmup_error:
            raise model_client.ModelCallError(warmup_error, "rejected")

    monkeypatch.setattr(model_client, "_FIXED_SPEECH", ("第一句", "第二句", "第三句"))
    monkeypatch.setattr(model_client, "synthesize_speech", warm)
    monkeypatch.setattr(model_client, "sleep", events.append)
    model_client._warm_speech()
    assert events == ["第一句", 0.2, "第二句"] + ([] if warmup_error else [0.2, "第三句"])


def test_cloud_tts_warmup_does_not_start_when_disabled(monkeypatch):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "MODEL_API_KEY", "test-key")
    monkeypatch.setattr(config, "TTS_WARMUP", False)
    monkeypatch.setattr(model_client, "_warmup", None)
    monkeypatch.setattr(model_client, "Thread", lambda **_: pytest.fail("Disabled warmup started"))
    model_client.start_speech_warmup()
