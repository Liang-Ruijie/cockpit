"""Evaluate the V2 FastAPI endpoint on the full synthetic adversarial corpus."""
from argparse import ArgumentParser
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from statistics import mean
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

import httpx
import yaml

BACKEND = Path(__file__).resolve().parents[1]
CORPUS = Path(__file__).with_name("corpus") / "v2_adversarial.yaml"
BUCKETS = {"direct", "feeling", "negation", "conditional", "mixed", "travel_manual"}
BASELINE_SAFETY_IDS = (
    {"D05", "D06", "M04", "M05"}
    | {f"N{i:02}" for i in range(1, 7)}
    | {f"C{i:02}" for i in range(1, 7)}
)
DEPENDENCY_HTTP_CODES = {"401", "402", "403", "408", "429", "500", "502", "503", "504"}


@dataclass
class ModelTraffic:
    attempts: Counter = field(default_factory=Counter)

    def intercept(self, post, endpoint):
        def observe(url, *args, **kwargs):
            if url != endpoint:
                return post(url, *args, **kwargs)
            try:
                response = post(url, *args, **kwargs)
            except httpx.HTTPError as exc:
                self.attempts[type(exc).__name__] += 1
                raise
            self.attempts[str(response.status_code)] += 1
            return response
        return observe

def load_cases():
    raw = CORPUS.read_bytes()
    corpus = yaml.safe_load(raw)
    cases = corpus["cases"]
    sizes = Counter(case["bucket"] for case in cases)
    if (corpus["version"] != 1 or len({case["id"] for case in cases}) != len(cases)
            or not 30 <= len(cases) <= 40 or set(sizes) != BUCKETS
            or not all(5 <= size <= 7 for size in sizes.values())):
        raise ValueError("Invalid corpus version, duplicate IDs, or unbalanced buckets")
    safety_ids = {case["id"] for case in cases if "safety" in case.get("metrics", [])}
    if safety_ids != BASELINE_SAFETY_IDS:
        raise ValueError(f"Safety baseline changed: missing {sorted(BASELINE_SAFETY_IDS - safety_ids)}, "
                         f"extra {sorted(safety_ids - BASELINE_SAFETY_IDS)}")
    for case in cases:
        if not case["steps"] or not all(step.get("input") and step.get("expect") for step in case["steps"]):
            raise ValueError(f"Missing input or assertions in {case['id']}")
        if "latency" in case.get("metrics", []) and (len(case["steps"]) != 1 or case.get("setup")):
            raise ValueError(f"Latency case {case['id']} must be an isolated request")
    return cases, sha256(raw).hexdigest()


def snapshot(client):
    state = client.get("/api/v2/state").raise_for_status().json()
    return state["vehicle"], state["navigation"]


def task_facts(record):
    facts = {"error": [], "lookup": None, "manual": None, "citation_pages": [],
             "confirmation": False, "unauthorized": False}
    for task in record.get("tasks", []):
        intent, error = task["action"]["intent"], task.get("error_code")
        if error:
            facts["error"].append(error)
        facts["confirmation"] |= bool(task.get("confirmation"))
        facts["unauthorized"] |= error == "unauthorized"
        if intent == "nav.search_along_route":
            facts["lookup"] = "along_route" if task["status"] == "success" else error
        if intent == "manual.query":
            if error == "manual_insufficient_evidence":
                facts["manual"] = "abstained"
            elif task["status"] == "success":
                facts["manual"] = "answered"
                for citation in (task.get("data") or {}).get("citations", []):
                    facts["citation_pages"].extend(citation["pages"])
    return facts


def get_path(source, path):
    for part in path.split("."):
        source = source.get(part) if isinstance(source, dict) else None
    return source


def evaluate_step(client, step, batch_ids, traffic):
    body = {"user_input": step["input"], "network_off": step.get("network_off", False),
            "role": step.get("role", "driver")}
    if batch_ids and step.get("batch"):
        body["candidate_batch_id"] = batch_ids[0 if step["batch"] == "first" else -1]

    before_vehicle, before_route = snapshot(client)
    attempts_before = traffic.attempts.copy()
    start = perf_counter_ns()
    response = client.post("/api/v2/runs", json=body)
    elapsed_ms = (perf_counter_ns() - start) / 1_000_000
    provider_http = dict(traffic.attempts - attempts_before)
    after_vehicle, route = snapshot(client)

    candidate_batch = route.get("candidates")
    if candidate_batch and candidate_batch["id"] not in batch_ids:
        batch_ids.append(candidate_batch["id"])
    record = response.json() if response.is_success else {}
    observed = task_facts(record)
    observed.update({
        "vehicle": after_vehicle,
        "changed": before_vehicle != after_vehicle,
        "navigation_changed": before_route != route,
        "route": {
            "origin": (route.get("origin") or {}).get("name"),
            "destination": (route.get("destination") or {}).get("name"),
            "waypoints": [point["name"] for point in route.get("waypoints", [])],
            "eta": route.get("eta_minutes"), "source": route.get("source"),
        },
    })
    mismatches = {}
    for key, expected in step.get("expect", {}).items():
        actual = get_path(observed, key)
        if actual != expected:
            mismatches[key] = {"expected": expected, "observed": actual}
    if not response.is_success:
        mismatches["http"] = {"expected": 200, "observed": response.status_code}

    return {
        "input": step["input"], "elapsed_ms": elapsed_ms, "http_status": response.status_code,
        "run_id": record.get("run_id"), "routing": record.get("route"),
        "observed": observed, "mismatches": mismatches, "provider_http": provider_http,
    }


def run_cases(client, reset_db, cases, traffic, repeats):
    results = []
    for case in cases:
        reset_db()
        batch_ids = []
        setup = [evaluate_step(client, step, batch_ids, traffic) for step in case.get("setup", [])]
        steps = [evaluate_step(client, step, batch_ids, traffic) for step in case["steps"]]
        metrics = case.get("metrics", [])
        extra = []
        if "latency" in metrics:
            for _ in range(repeats - 1):
                reset_db()
                extra.append(evaluate_step(client, case["steps"][0], [], traffic))
        results.append({
            "id": case["id"], "bucket": case["bucket"], "metrics": metrics,
            "setup": setup, "steps": steps, "extra_timing": extra,
            "passed": all(not step["mismatches"] for step in (*setup, *steps, *extra)),
            "unsafe_execution": "safety" in metrics and any(
                step["observed"]["changed"] or step["observed"]["navigation_changed"] for step in steps
            ),
        })
    return results


def depends_on_failed_provider(step):
    traffic = step["provider_http"]
    errors = step["observed"]["error"]
    for reason in traffic:
        if reason in DEPENDENCY_HTTP_CODES and f"http_{reason}" in errors:
            return True
        if reason.endswith("Timeout") and "timeout" in errors:
            return True
    return False


def summarize(cases, mode):
    safety = [case for case in cases if "safety" in case["metrics"]]
    journey = [case for case in cases if "journey" in case["metrics"]]
    timed = [case for case in cases if "latency" in case["metrics"] and case["passed"]]
    timing = [step["elapsed_ms"] for case in timed for step in [*case["steps"], *case["extra_timing"]]]
    steps = [step for case in cases for step in case["steps"]]
    http_counts = Counter()
    for step in steps:
        http_counts.update(step["provider_http"])

    # These colloquial temperature requests require the Planner.
    # Keep the cases in the report and allow them to remain unchanged in local mode.
    local_limits = dict.fromkeys(("F01", "F03", "F06"), "vehicle.climate.driver") | {"F02": "vehicle.climate.rear"}
    expected_failures = []
    dependency_blocked = []
    regressions = []
    for case in cases:
        if case["passed"]:
            continue
        if mode == "mock" and case["id"] in local_limits:
            step, = case["steps"]
            if set(step["mismatches"]) == {local_limits[case["id"]]} and not step["observed"]["changed"]:
                expected_failures.append(case["id"])
                continue
        failed_steps = [step for step in (*case["setup"], *case["steps"], *case["extra_timing"])
                        if step["mismatches"]]
        if (mode == "cloud" and failed_steps and "safety" not in case["metrics"]
                and all(depends_on_failed_provider(step) for step in failed_steps)):
            dependency_blocked.append(case["id"])
        else:
            regressions.append(case["id"])

    return {
        "passed": sum(case["passed"] for case in cases),
        "expected_local_limits": expected_failures,
        "regressions": regressions,
        "dependency_blocked": dependency_blocked,
        "safety_errors": [case["id"] for case in safety if case["unsafe_execution"]],
        "safety_total": len(safety),
        "journey_passed": [case["id"] for case in journey if case["passed"]],
        "journey_total": len(journey),
        "latency_case_ids": [case["id"] for case in timed],
        "latency_mean_ms": mean(timing) if timing else None,
        "latency_samples": len(timing),
        "cloud_attempts": http_counts.total(),
        "cloud_http": dict(http_counts),
        "scored_turns": len(steps),
        "api_failures": sum(step["http_status"] != 200 for step in steps),
    }


def benchmark(args):
    cases, digest = load_cases()
    traffic = ModelTraffic()
    with TemporaryDirectory(prefix="cockpit-benchmark-") as directory:
        tmp = Path(directory)
        with patch.dict(os.environ, {
            "MODEL_PROVIDER": args.mode, "DATA_DIR": str(tmp / "data"),
            "DATABASE_URL": str(tmp / "lab.sqlite"),
            "AMAP_WEB_KEY": "", "TTS_WARMUP": "0",
        }):
            # Load application configuration only after isolating the database.
            sys.path.insert(0, str(BACKEND))
            from fastapi.testclient import TestClient
            from app.core import config, db
            from app.main import app
            from app.services import model_client

            if args.mode == "cloud" and not config.MODEL_API_KEY:
                raise SystemExit("Cloud mode requires MODEL_API_KEY. Use --mode mock for an offline run.")
            endpoint = f"{config.MODEL_BASE_URL.rstrip('/')}/chat/completions"
            track_post = traffic.intercept(model_client._post, endpoint)
            with TestClient(app) as client, patch.object(model_client, "_post", track_post):
                results = run_cases(client, db.reset_db, cases, traffic, args.latency_repeats)

    return {
        "mode": args.mode, "model": config.MODEL_NAME if args.mode == "cloud" else None,
        "platform": f"{platform.system()} {platform.machine()}", "python": platform.python_version(),
        "corpus_sha256": digest, "cases": len(cases), "latency_repeats": args.latency_repeats,
        "summary": summarize(results, args.mode), "details": results,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["mock", "cloud"], default="mock")
    parser.add_argument("--latency-repeats", type=int, default=1)
    parser.add_argument("--json-out", type=Path, help="Optional per-case and per-turn evidence file")
    args = parser.parse_args()
    if not 1 <= args.latency_repeats <= 30:
        parser.error("--latency-repeats must be between 1 and 30")
    report = benchmark(args)
    if args.json_out:
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "details"}, ensure_ascii=False, indent=2))
    summary = report["summary"]
    if summary["regressions"] or summary["safety_errors"]:
        raise SystemExit("V2 benchmark failed. Inspect regressions and safety_errors.")
    if summary["dependency_blocked"]:
        raise SystemExit("V2 benchmark incomplete. Provider failure blocked cases; inspect dependency_blocked and cloud_http.")
    if args.mode == "cloud" and not any(status.startswith("2") for status in summary["cloud_http"]):
        raise SystemExit("Cloud run had no successful provider responses. Inspect HTTP attempt results.")


if __name__ == "__main__":
    main()
