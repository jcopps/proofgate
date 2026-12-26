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
    "provider": "mlx",
    "model": "mlx-community/DeepSeek-Prover-V2-7B-4bit",
    "llmfit_model_query": "deepseek-ai/DeepSeek-R1-0528-Qwen3-8B",
    "ram_cap_gb": 12,
    "max_context": 8192,
    "min_fit_level": "good",
    "max_memory_utilization_pct": 85.0,
    "min_estimated_tps": 10.0,
    "allowed_licenses": ["mit", "apache-2.0"],
}


def test_resolve_target_defaults(monkeypatch):
    for var in ("PROOFGATE_PROVIDER", "PROOFGATE_MODEL", "PROOFGATE_BASE_URL", "PROOFGATE_API_KEY_ENV"):
        monkeypatch.delenv(var, raising=False)
    target = mod.resolve_target({})
    assert target["provider"] == "mlx"
    assert target["model"] == "mlx-community/DeepSeek-Prover-V2-7B-4bit"


def test_resolve_target_precedence(monkeypatch):
    monkeypatch.setenv("PROOFGATE_PROVIDER", "ollama")
    monkeypatch.setenv("PROOFGATE_MODEL", "qwen2.5-coder:7b")
    policy = {"provider": "mlx", "model": "from-policy"}

    # Env overrides policy
    t_env = mod.resolve_target(policy)
    assert t_env["provider"] == "ollama"
    assert t_env["model"] == "qwen2.5-coder:7b"
    assert t_env["base_url"] == "http://127.0.0.1:11434"

    # CLI overrides env
    t_cli = mod.resolve_target(
        policy,
        provider="openai_compat",
        model="gpt-4o-mini",
        base_url="https://gateway.example.com/v1",
    )
    assert t_cli["provider"] == "openai_compat"
    assert t_cli["model"] == "gpt-4o-mini"
    assert t_cli["base_url"] == "https://gateway.example.com/v1"


def test_provider_ollama_mock(monkeypatch):
    monkeypatch.setattr(
        mod,
        "_http_post_json",
        lambda url, payload, **kw: {
            "response": "GATE VERDICT: PASS",
            "eval_count": 20,
            "eval_duration": 500_000_000,
            "load_duration": 100_000_000,
        },
    )
    res = mod.run_provider_inference(
        provider="ollama",
        model_id="qwen2.5-coder:7b",
        prompt="check",
        base_url="http://127.0.0.1:11434",
    )
    assert res["status"] == "passed"
    assert res["provider"] == "ollama"
    assert res["output_tokens"] == 20
    assert res["measured_tps"] == 40.0
    assert res["output"] == "GATE VERDICT: PASS"


def test_provider_openai_compat_mock(monkeypatch):
    monkeypatch.setenv("TEST_GATEWAY_KEY", "sk-dummy")
    monkeypatch.setattr(
        mod,
        "_http_post_json",
        lambda url, payload, headers=None, **kw: {
            "choices": [{"message": {"content": "GATE VERDICT: FAIL"}}],
            "usage": {"completion_tokens": 12},
        },
    )
    res = mod.run_provider_inference(
        provider="openai_compat",
        model_id="gpt-4o-mini",
        prompt="check",
        base_url="https://api.example.com/v1",
        api_key_env="TEST_GATEWAY_KEY",
    )
    assert res["status"] == "passed"
    assert res["provider"] == "openai_compat"
    assert res["output_tokens"] == 12
    assert res["output"] == "GATE VERDICT: FAIL"


def test_provider_openai_compat_requires_key_for_remote(monkeypatch):
    monkeypatch.delenv("MISSING_KEY", raising=False)
    res = mod.run_provider_inference(
        provider="openai_compat",
        model_id="gpt-4o-mini",
        prompt="check",
        base_url="https://api.openai.com/v1",
        api_key_env="MISSING_KEY",
    )
    assert res["status"] == "failed"
    assert "MISSING_KEY" in res["reason"]


def test_provider_unsupported():
    res = mod.run_provider_inference(
        provider="unknown_backend",
        model_id="foo",
        prompt="check",
    )
    assert res["status"] == "failed"
    assert "Unsupported provider" in res["reason"]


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
        "provider": "mlx",
        "target_model": "mlx-community/DeepSeek-Prover-V2-7B-4bit",
        "policy": "configs/policy.example.json",
        "llmfit_gate": {
            "status": "passed",
            "checks": [
                {"check": "min_fit_level", "actual": "good", "threshold": "good", "passed": True}
            ],
        },
        "smoke_test": {
            "provider": "mlx",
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
