#!/usr/bin/env python3
"""Enterprise CI/CD gate for local LLM hardware fit and optional ephemeral MLX smoke tests.

Uses:
  1. `llmfit` (if the target model is indexed) to validate hardware fit, memory
     utilization, license, and baseline throughput against a JSON policy.
  2. Optional isolated MLX inference smoke test (`mlx-lm`) inside a dedicated
     removable scope (local HF cache + venv) so self-hosted runners stay clean.

Stdlib-only. Exits 0 when all enabled gates pass, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

FIT_RANK = {"too_tight": 0, "marginal": 1, "good": 2, "perfect": 3}


def run_llmfit_check(policy: dict[str, Any]) -> dict[str, Any]:
    """Evaluate the configured model against `llmfit` policy thresholds."""
    if not shutil.which("llmfit"):
        return {
            "status": "skipped",
            "reason": "llmfit binary not found on PATH",
        }

    model_query = policy.get("llmfit_model_query") or policy["model"]
    cmd = ["llmfit", "--no-dashboard", "--codes", "--json"]
    if ram_cap := policy.get("ram_cap_gb"):
        cmd.extend(["--ram", f"{ram_cap}G"])
    if max_ctx := policy.get("max_context"):
        cmd.extend(["--max-context", str(max_ctx)])
    cmd.extend(["info", model_query])

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        return {
            "status": "skipped",
            "model_query": model_query,
            "reason": f"llmfit lookup returned exit {proc.returncode}: {proc.stderr.strip() or proc.stdout.strip()}",
        }

    payload = json.loads(proc.stdout)
    models = payload.get("models") if isinstance(payload, dict) else None
    if isinstance(models, list) and models:
        data = models[0]
    elif isinstance(payload, dict) and "fit_level" in payload:
        data = payload
    else:
        return {
            "status": "skipped",
            "model_query": model_query,
            "reason": "llmfit returned no matching model entry",
        }
    checks: list[dict[str, Any]] = []

    fit_level = str(data.get("fit_level", "too_tight")).lower()
    min_fit = str(policy.get("min_fit_level", "good")).lower()
    checks.append(
        {
            "check": "min_fit_level",
            "actual": fit_level,
            "threshold": min_fit,
            "passed": FIT_RANK.get(fit_level, 0) >= FIT_RANK.get(min_fit, 2),
        }
    )

    mem_pct = float(data.get("utilization_pct") or 0.0)
    max_mem_pct = float(policy.get("max_memory_utilization_pct", 85.0))
    checks.append(
        {
            "check": "max_memory_utilization_pct",
            "actual": mem_pct,
            "threshold": max_mem_pct,
            "passed": mem_pct <= max_mem_pct,
        }
    )

    est_tps = float(data.get("estimated_tps") or 0.0)
    min_tps = float(policy.get("min_estimated_tps", 0.0))
    checks.append(
        {
            "check": "min_estimated_tps",
            "actual": est_tps,
            "threshold": min_tps,
            "passed": est_tps >= min_tps,
        }
    )

    allowed_licenses = [lic.lower() for lic in policy.get("allowed_licenses", [])]
    if allowed_licenses:
        actual_lic = str(data.get("license") or "unknown").lower()
        checks.append(
            {
                "check": "allowed_licenses",
                "actual": actual_lic,
                "threshold": allowed_licenses,
                "passed": actual_lic in allowed_licenses,
            }
        )

    all_passed = all(c["passed"] for c in checks)
    return {
        "status": "passed" if all_passed else "failed",
        "model_query": model_query,
        "best_quant": data.get("best_quant"),
        "runtime": data.get("runtime"),
        "memory_required_gb": data.get("memory_required_gb"),
        "memory_available_gb": data.get("memory_available_gb"),
        "checks": checks,
    }


def run_mlx_smoke_test(
    policy: dict[str, Any],
    sandbox_dir: Path,
    model_override: str | None = None,
) -> dict[str, Any]:
    """Run a single-prompt MLX generation smoke test using an isolated HF cache."""
    smoke_cfg = policy.get("smoke_test", {})
    model_id = model_override or policy["model"]
    prompt = smoke_cfg.get(
        "prompt",
        "Prove in Lean 4: theorem add_comm_ex (a b : Nat) : a + b = b + a := by",
    )
    max_tokens = int(smoke_cfg.get("max_tokens", 128))
    min_tps = float(smoke_cfg.get("min_measured_tps", 0.0))

    hf_cache = sandbox_dir / ".hf_cache"
    hf_cache.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(hf_cache)
    os.environ["HF_HUB_CACHE"] = str(hf_cache / "hub")
    # Avoid hf-xet token-refresh stalls behind corporate/local HTTP proxies.
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

    try:
        from mlx_lm import generate, load
    except ImportError as exc:
        return {
            "status": "failed",
            "model": model_id,
            "reason": f"mlx-lm is not installed in the active Python environment: {exc}",
        }

    t_load_start = time.perf_counter()
    model, tokenizer = load(model_id)
    load_seconds = time.perf_counter() - t_load_start

    messages = [{"role": "user", "content": prompt}]
    if getattr(tokenizer, "chat_template", None):
        formatted_prompt = tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
    else:
        formatted_prompt = prompt

    t_gen_start = time.perf_counter()
    output = generate(
        model,
        tokenizer,
        prompt=formatted_prompt,
        max_tokens=max_tokens,
        verbose=False,
    )
    gen_seconds = time.perf_counter() - t_gen_start

    output_tokens = len(tokenizer.encode(output))
    measured_tps = output_tokens / gen_seconds if gen_seconds > 0 else 0.0

    passed = output_tokens > 0 and measured_tps >= min_tps
    return {
        "status": "passed" if passed else "failed",
        "model": model_id,
        "load_seconds": round(load_seconds, 2),
        "gen_seconds": round(gen_seconds, 2),
        "output_tokens": output_tokens,
        "measured_tps": round(measured_tps, 2),
        "min_measured_tps": min_tps,
        "hf_cache_dir": str(hf_cache),
        "output_preview": output[:600],
    }


def format_step_summary(report: dict[str, Any]) -> str:
    """Format a concise Markdown summary suitable for $GITHUB_STEP_SUMMARY."""
    status_icon = "PASS" if report.get("overall_status") == "passed" else "FAIL"
    lines = [
        f"## proofgate Result: **{status_icon}**",
        "",
        f"- **Target model:** `{report.get('target_model')}`",
        f"- **Policy:** `{report.get('policy')}`",
    ]
    llmfit_gate = report.get("llmfit_gate")
    if llmfit_gate:
        lines.extend(["", f"### llmfit Policy Gate: `{llmfit_gate['status'].upper()}`"])
        if llmfit_gate.get("checks"):
            lines.extend(
                [
                    "",
                    "| Check | Actual | Threshold | Result |",
                    "| --- | --- | --- | --- |",
                ]
            )
            for chk in llmfit_gate["checks"]:
                res = "PASS" if chk["passed"] else "FAIL"
                lines.append(
                    f"| `{chk['check']}` | `{chk['actual']}` | `{chk['threshold']}` | **{res}** |"
                )
        elif llmfit_gate.get("reason"):
            lines.append(f"\n> {llmfit_gate['reason']}")

    smoke = report.get("mlx_smoke_test")
    if smoke:
        lines.extend(["", f"### MLX Smoke Test: `{smoke['status'].upper()}`"])
        if "measured_tps" in smoke:
            lines.append(
                f"- Load: `{smoke['load_seconds']} s` | Gen: `{smoke['gen_seconds']} s` "
                f"| Tokens: `{smoke['output_tokens']}` | Speed: **`{smoke['measured_tps']} tok/s`** "
                f"(min `{smoke['min_measured_tps']} tok/s`)"
            )
        elif smoke.get("reason"):
            lines.append(f"\n> {smoke['reason']}")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="CI/CD hardware-fit and ephemeral MLX smoke-test gate."
    )
    parser.add_argument(
        "--policy",
        type=Path,
        default=Path("configs/policy.example.json"),
        help="Path to JSON policy file.",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Force-enable the ephemeral MLX inference smoke test.",
    )
    parser.add_argument(
        "--skip-llmfit",
        action="store_true",
        help="Skip the llmfit catalog policy gate.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override target Hugging Face MLX model ID for smoke testing.",
    )
    parser.add_argument(
        "--sandbox-dir",
        type=Path,
        default=Path(".sandbox-prover-v2"),
        help="Isolated directory for HF model cache during smoke tests.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path("reports/llm-gate-report.json"),
        help="Path to write the JSON CI report.",
    )
    args = parser.parse_args()

    policy = json.loads(args.policy.read_text())
    report: dict[str, Any] = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "policy": str(args.policy),
        "target_model": args.model or policy["model"],
        "llmfit_gate": None,
        "mlx_smoke_test": None,
    }

    failed = False
    if not args.skip_llmfit:
        llmfit_res = run_llmfit_check(policy)
        report["llmfit_gate"] = llmfit_res
        if llmfit_res["status"] == "failed":
            failed = True

    run_smoke = args.smoke_test or policy.get("smoke_test", {}).get("enabled", False)
    if run_smoke:
        smoke_res = run_mlx_smoke_test(policy, args.sandbox_dir.resolve(), args.model)
        report["mlx_smoke_test"] = smoke_res
        if smoke_res["status"] == "failed":
            failed = True

    report["overall_status"] = "failed" if failed else "passed"

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n")

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(format_step_summary(report))

    print(json.dumps(report, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
