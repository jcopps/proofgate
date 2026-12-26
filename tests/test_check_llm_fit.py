"""Unit tests for scripts/check_llm_fit.py (no network, GPU, or llmfit binary required)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "check_llm_fit.py"

spec = importlib.util.spec_from_file_location("check_llm_fit", SCRIPT_PATH)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
sys.modules["check_llm_fit"] = mod
spec.loader.exec_module(mod)


def _sample_llmfit_payload(
    *,
    fit_level: str = "good",
    utilization_pct: float = 81.8,
    estimated_tps: float = 10.1,
    license_name: str = "mit",
) -> str:
    return json.dumps(
        {
            "models": [
                {
                    "name": "deepseek-ai/DeepSeek-R1-0528-Qwen3-8B",
                    "fit_level": fit_level,
                    "best_quant": "mlx-8bit",
                    "runtime": "mlx",
                    "memory_required_gb": 9.82,
                    "memory_available_gb": 12.0,
                    "utilization_pct": utilization_pct,
                    "estimated_tps": estimated_tps,
                    "license": license_name,
                }
            ]
        }
    )


BASE_POLICY = {
    "model": "mlx-community/DeepSeek-Prover-V2-7B-4bit",
    "llmfit_model_query": "deepseek-ai/DeepSeek-R1-0528-Qwen3-8B",
    "ram_cap_gb": 12,
    "max_context": 8192,
    "min_fit_level": "good",
    "max_memory_utilization_pct": 85.0,
    "min_estimated_tps": 10.0,
    "allowed_licenses": ["mit", "apache-2.0"],
}


def test_llmfit_gate_passes_valid_model(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda _: "/usr/local/bin/llmfit")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, _sample_llmfit_payload(), ""),
    )
    res = mod.run_llmfit_check(BASE_POLICY)
    assert res["status"] == "passed"
    assert all(c["passed"] for c in res["checks"])
    assert res["best_quant"] == "mlx-8bit"


def test_llmfit_gate_fails_on_memory_and_license(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda _: "/usr/local/bin/llmfit")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            a[0],
            0,
            _sample_llmfit_payload(utilization_pct=93.5, license_name="gpl-3.0"),
            "",
        ),
    )
    res = mod.run_llmfit_check(BASE_POLICY)
    assert res["status"] == "failed"
    by_name = {c["check"]: c["passed"] for c in res["checks"]}
    assert by_name["max_memory_utilization_pct"] is False
    assert by_name["allowed_licenses"] is False
    assert by_name["min_fit_level"] is True


def test_llmfit_gate_fails_on_low_fit_and_speed(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda _: "/usr/local/bin/llmfit")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            a[0],
            0,
            _sample_llmfit_payload(fit_level="marginal", estimated_tps=4.2),
            "",
        ),
    )
    res = mod.run_llmfit_check(BASE_POLICY)
    assert res["status"] == "failed"
    by_name = {c["check"]: c["passed"] for c in res["checks"]}
    assert by_name["min_fit_level"] is False
    assert by_name["min_estimated_tps"] is False


def test_llmfit_gate_skips_when_binary_missing(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda _: None)
    res = mod.run_llmfit_check(BASE_POLICY)
    assert res["status"] == "skipped"


def test_llmfit_gate_skips_when_no_model_returned(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda _: "/usr/local/bin/llmfit")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, '{"models": []}', ""),
    )
    res = mod.run_llmfit_check(BASE_POLICY)
    assert res["status"] == "skipped"


def test_format_step_summary_contains_table():
    report = {
        "overall_status": "passed",
        "target_model": "mlx-community/DeepSeek-Prover-V2-7B-4bit",
        "policy": "configs/policy.example.json",
        "llmfit_gate": {
            "status": "passed",
            "checks": [
                {"check": "min_fit_level", "actual": "good", "threshold": "good", "passed": True}
            ],
        },
        "mlx_smoke_test": {
            "status": "passed",
            "load_seconds": 1.89,
            "gen_seconds": 5.33,
            "output_tokens": 129,
            "measured_tps": 24.22,
            "min_measured_tps": 10.0,
        },
    }
    md = mod.format_step_summary(report)
    assert "## proofgate Result: **PASS**" in md
    assert "`min_fit_level`" in md
    assert "24.22 tok/s" in md
