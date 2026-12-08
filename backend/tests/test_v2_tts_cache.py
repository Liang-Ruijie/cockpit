from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx

from app.core import config
from app.services import model_client


def test_concurrent_cache_miss_shares_a_request_and_disk_reuses_audio(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "MODEL_PROVIDER", "cloud")
    monkeypatch.setattr(config, "MODEL_API_KEY", "test-key")
    monkeypatch.setattr(config, "TTS_CACHE_DIR", tmp_path)
    audio = b"RIFF" + bytes(4) + b"WAVE" + bytes(80)
    first = Event()
    release = Event()
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs["json"])
        first.set()
        assert release.wait(2)
        return httpx.Response(200, content=audio, request=httpx.Request("POST", url))

    monkeypatch.setattr(model_client, "_post", post)
    text = "缓存并发测试"
    with ThreadPoolExecutor(max_workers=5) as pool:
        requests = [pool.submit(model_client.synthesize_speech, text) for _ in range(5)]
        try:
            assert first.wait(2)
        finally:
            release.set()
        assert [result.result(timeout=2) for result in requests] == [audio] * 5
    assert len(calls) == 1
    with model_client._SPEECH_LOCK:
        model_client._SPEECH_CACHE.clear()
    assert model_client.synthesize_speech(text) == audio
    assert len(calls) == 1
    assert model_client.synthesize_speech(text, "another-voice") == audio
    assert len(calls) == 2
