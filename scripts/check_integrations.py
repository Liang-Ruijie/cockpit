"""Run real dependency probes in an isolated DB, or inspect the live demo read-only."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


class ProbeFailure(Exception):
    """A concise check result that is safe to print."""


def probe(name, action):
    start = perf_counter()
    try:
        detail = action()
    except ProbeFailure as error:
        print(f"未通过 · {name} · {error} · {(perf_counter() - start) * 1000:.0f} ms", flush=True)
        return False
    print(f"通过 · {name} · {detail} · {(perf_counter() - start) * 1000:.0f} ms", flush=True)
    return True


def ensure(condition, error):
    if not condition:
        raise ProbeFailure(error)


def run(client, phrase):
    response = client.post("/api/v2/runs", json={"user_input": phrase})
    ensure(response.is_success, f"HTTP {response.status_code}")
    record = response.json()
    ensure(not record["pending_confirmations"], "验证指令意外产生待确认操作")
    return record["tasks"]


def check_natural(client, reset_db):
    import yaml

    path = ROOT / "backend/tests/corpus/v2_natural_utterances.yaml"
    cases = yaml.safe_load(path.read_text())["cases"]
    turns = 0
    for case in cases:
        reset_db()
        for phrase in case.get("setup", []):
            ensure(all(task["status"] == "success" for task in run(client, phrase)), f"{case['id']} 初始化失败")
        for step in case["steps"]:
            tasks = run(client, step["input"])
            actual = [(task["action"]["intent"], task["status"]) for task in tasks]
            expected = list(zip(step["intents"], step["statuses"], strict=True))
            errors = [task["error_code"] for task in tasks if task.get("error_code")]
            ensure(actual == expected, f"{case['id']} 返回 {actual}，错误 {errors}")
            turns += 1
    return f"{len(cases)} 个场景，{turns} 轮"


def check_cloud(client, reset_db):
    from app.services import model_client

    def planner():
        try:
            reply = model_client.get_model_client()._chat([{"role": "user", "content": "只回复 OK"}])
        except model_client.ModelCallError as error:
            raise ProbeFailure(error.code) from None
        ensure(isinstance(reply, str) and reply.strip(), "模型未返回有效文本")
        return "真实模型已响应"

    def cold_speech():
        try:
            endpoint = model_client._voice_endpoint("tts")
            # Go straight to the same upstream adapter so a cached WAV cannot pass this check.
            audio = model_client._request_speech(endpoint, "座舱语音验收，请稍候。", "stella")
        except model_client.ModelCallError as error:
            raise ProbeFailure(error.code) from None
        return f"上游已返回有效 WAV，{len(audio)} 字节"

    planner_ok = probe("DeepSeek 模型", planner)
    tts_ok = probe("DeepSeek 未缓存 TTS", cold_speech)
    if not planner_ok:
        print("跳过 · 真实口语回归 · 模型探针未通过")
        return False
    natural_ok = probe("真实口语回归", lambda: check_natural(client, reset_db))
    return tts_ok and natural_ok


def check_amap(client):
    from app.core import config

    ensure(config.AMAP_WEB_KEY, "AMAP_WEB_KEY 未配置")

    def route():
        task, = run(client, "导航去上海虹桥站")
        result = (task.get("data") or {}).get("navigation") or {}
        ensure(result.get("source") == "amap" and len(result.get("polyline", [])) >= 2,
               f"路线未取得高德数据（{task.get('error_code') or result.get('source')}）")
        return f"高德路线，{result['distance_km']} 公里，预计 {result['eta_minutes']} 分钟"

    def candidates():
        task, = run(client, "顺路找一家螺蛳粉店")
        result = (task.get("data") or {}).get("navigation") or {}
        batch = result.get("candidates") or {}
        ensure(batch.get("source") == "amap" and batch.get("items"),
               f"候选未取得高德数据（{task.get('error_code') or batch.get('source')}）")
        return f"高德 POI，{len(batch['items'])} 条"

    def weather():
        task, = run(client, "上海今天天气怎么样")
        result = (task.get("data") or {}).get("weather") or {}
        ensure(result.get("source") == "amap_weather" and result.get("report_time"),
               f"天气未取得高德实况（{task.get('error_code') or result.get('source')}）")
        return f"高德实况，发布于 {result['report_time']}"

    route_ok = probe("高德路线", route)
    poi_ok = probe("高德 POI", candidates)
    weather_ok = probe("高德天气", weather)
    return route_ok and poi_ok and weather_ok


def check_preview():
    port = int(os.environ.get("COCKPIT_PREVIEW_PORT", "8186"))
    ensure(1 <= port <= 65535, "无效预览端口")
    origin = f"http://127.0.0.1:{port}"
    dist = ROOT / "frontend/dist"

    def get(path):
        with urlopen(origin + path, timeout=5) as response:
            return response.read()

    def assets():
        index = get("/")
        ensure((dist / "index.html").is_file() and (dist / "index.html").read_bytes() == index, "页面与本地构建不一致")
        paths = re.findall(rb'["\']/?(assets/[^"\'<>]+[.](?:js|css))["\']', index)
        ensure(paths, "页面未包含生产构建资源")
        for raw_path in paths:
            path = raw_path.decode()
            ensure(get("/" + path) == (dist / path).read_bytes(), f"资源不一致：{path}")
        state = json.loads(get("/api/v2/state"))
        ensure("vehicle" in state and "navigation" in state, "车况或路线缺失")
        return f"端口 {port}，页面和 {len(paths)} 个资源匹配，车况接口可读"

    def ownership():
        if not shutil.which("lsof"):
            raise ProbeFailure("缺少 lsof，无法核实端口所有者")
        listeners = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                                   capture_output=True, text=True, check=False)
        pids = set(listeners.stdout.split())
        ensure(len(pids) == 1, f"预期一个监听进程，实际 {len(pids)} 个")
        if sys.platform == "darwin" and shutil.which("launchctl"):
            jobs = subprocess.run(["launchctl", "list"], capture_output=True, text=True, check=False)
            ensure(jobs.returncode == 0, "无法读取 launchctl 任务")
            launch_jobs = {parts[2]: parts[0] for line in jobs.stdout.splitlines()
                           if len(parts := line.split()) == 3
                           and parts[2].startswith("local.cockpit-agent-lab.")
                           and parts[2].endswith(f"-{port}")}
            ensure(len(launch_jobs) <= 1, f"同一端口存在多个项目启动任务：{', '.join(launch_jobs)}")
            if launch_jobs:
                label, job_pid = next(iter(launch_jobs.items()))
                ensure(job_pid in pids, f"已登记的启动任务未持有端口：{label}")
                return f"监听 PID {job_pid}，已登记 {label}"
        return f"监听 PID {next(iter(pids))}"

    owner_ok = probe("预览进程所有权", ownership)
    assets_ok = probe("预览页面与只读接口", assets)
    return owner_ok and assets_ok


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("cloud", "amap", "preview"))
    args = parser.parse_args()
    if args.mode == "preview":
        return check_preview()

    with TemporaryDirectory(prefix="cockpit-integration-") as directory:
        os.environ.update(
            DATABASE_URL=str(Path(directory) / "probe.sqlite"), DATA_DIR=directory,
            MODEL_PROVIDER="cloud" if args.mode == "cloud" else "mock",
            TTS_WARMUP="0", TTS_CACHE_DIR="",
        )
        if args.mode == "cloud":
            os.environ["AMAP_WEB_KEY"] = ""
        sys.path.insert(0, str(ROOT / "backend"))
        from fastapi.testclient import TestClient
        from app.core.db import reset_db
        from app.main import app

        with TestClient(app) as client:
            return check_cloud(client, reset_db) if args.mode == "cloud" else check_amap(client)


if __name__ == "__main__":
    try:
        sys.exit(0 if main() else 1)
    except (OSError, ValueError, ProbeFailure) as error:
        # Never print provider URLs or headers because credentials may be present.
        print(f"验收未完成 · {error if isinstance(error, ProbeFailure) else type(error).__name__}", file=sys.stderr)
        sys.exit(1)
