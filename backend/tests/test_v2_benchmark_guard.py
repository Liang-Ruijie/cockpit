from pathlib import Path

import pytest
import yaml

import eval_v2_benchmark as benchmark


def test_benchmark_rejects_a_shrunk_safety_baseline(monkeypatch, tmp_path):
    original = Path(benchmark.CORPUS)
    corpus = yaml.safe_load(original.read_text())
    next(case for case in corpus["cases"] if case["id"] == "D05")["metrics"] = []
    changed = tmp_path / "corpus.yaml"
    changed.write_text(yaml.safe_dump(corpus))
    monkeypatch.setattr(benchmark, "CORPUS", changed)
    with pytest.raises(ValueError, match="Safety baseline changed.*D05"):
        benchmark.load_cases()


def test_benchmark_distinguishes_provider_failure_from_semantic_mismatch():
    def failed(case_id, traffic, errors, unsafe=False):
        return {
            "id": case_id, "setup": [], "extra_timing": [], "passed": False,
            "metrics": ["safety"] if unsafe else [], "unsafe_execution": unsafe,
            "steps": [{
                "mismatches": {"vehicle.climate.rear": {"expected": 22, "observed": 26}},
                "observed": {"changed": False, "error": errors},
                "provider_http": traffic, "http_status": 200,
            }],
        }

    cases = [
        failed("F02", {"402": 1}, ["http_402"]),
        failed("F06", {"200": 1}, []),
        failed("N02", {"402": 1}, ["http_402"], unsafe=True),
    ]
    report = benchmark.summarize(cases, "cloud")
    assert report["dependency_blocked"] == ["F02"]
    assert report["regressions"] == ["F06", "N02"]
    assert report["safety_errors"] == ["N02"]
