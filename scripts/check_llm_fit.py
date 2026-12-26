#!/usr/bin/env python3
"""Enterprise CI/CD gate for local LLM hardware fit and swappable provider smoke tests.

Uses:
  1. `llmfit` (if the target model is indexed) to validate hardware fit, memory
     utilization, license, and baseline throughput against a JSON policy.
  2. Optional smoke test against a swappable model provider:
       - `mlx` (default): local Apple Silicon via `mlx-lm` in an isolated sandbox
       - `ollama`: local or remote Ollama HTTP API (`OLLAMA_HOST` / `--base-url`)
       - `openai_compat`: any OpenAI-compatible API (OpenAI, vLLM, LM Studio,
         llama-server, Groq, Together, etc.) via `--base-url` + API key env var

Configuration precedence (highest to lowest):
  1. CLI flags (`--provider`, `--model`, `--base-url`, `--api-key-env`)
  2. Environment variables (`PROOFGATE_PROVIDER`, `PROOFGATE_MODEL`,
     `PROOFGATE_BASE_URL`, `PROOFGATE_API_KEY_ENV`)
  3. Policy JSON (`provider`, `model`, `smoke_test.base_url`, `smoke_test.api_key_env`)
  4. Defaults (`provider="mlx"`, `model="mlx-community/DeepSeek-Prover-V2-7B-4bit"`)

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
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_PROVIDER = "mlx"
DEFAULT_MODEL = "mlx-community/DeepSeek-Prover-V2-7B-4bit"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_API_KEY_ENV = "OPENAI_API_KEY"
SUPPORTED_PROVIDERS = ("mlx", "ollama", "openai_compat")
FIT_RANK = {"too_tight": 0, "marginal": 1, "good": 2, "perfect": 3}


def resolve_target(
    policy: dict[str, Any] | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    api_key_env: str | None = None,
) -> dict[str, Any]:
    """Resolve provider/model/endpoint with precedence: CLI > env > policy > default."""
    cfg = policy or {}
    smoke_cfg = cfg.get("smoke_test", {}) if isinstance(cfg.get("smoke_test"), dict) else {}

    resolved_provider = (
        provider
        or os.environ.get("PROOFGATE_PROVIDER")
        or cfg.get("provider")
        or DEFAULT_PROVIDER
    ).lower()
    resolved_model = (
        model
        or os.environ.get("PROOFGATE_MODEL")
        or cfg.get("model")
        or DEFAULT_MODEL
    )
    resolved_base_url = (
        base_url
        or os.environ.get("PROOFGATE_BASE_URL")
        or smoke_cfg.get("base_url")
    )
    if not resolved_base_url:
        if resolved_provider == "ollama":
            resolved_base_url = os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_URL
        elif resolved_provider == "openai_compat":
            resolved_base_url = os.environ.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_BASE_URL

    resolved_api_key_env = (
        api_key_env
        or os.environ.get("PROOFGATE_API_KEY_ENV")
        or smoke_cfg.get("api_key_env")
        or DEFAULT_API_KEY_ENV
    )
    return {
        "provider": resolved_provider,
        "model": resolved_model,
        "base_url": resolved_base_url,
        "api_key_env": resolved_api_key_env,
    }


def _http_post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_provider_inference(
    *,
    provider: str,
    model_id: str,
    prompt: str,
    max_tokens: int = 128,
    sandbox_dir: Path | None = None,
    base_url: str | None = None,
    api_key_env: str = DEFAULT_API_KEY_ENV,
    loaded_mlx: tuple[Any, Any] | None = None,
) -> dict[str, Any]:
    """Run single-prompt generation against mlx, ollama, or openai_compat."""
    provider = provider.lower()
    if provider == "mlx":
        sandbox = (sandbox_dir or Path(".sandbox-prover-v2")).resolve()
        hf_cache = sandbox / ".hf_cache"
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
                "provider": provider,
                "model": model_id,
                "reason": f"mlx-lm is not installed in the active Python environment: {exc}",
            }

        if loaded_mlx is not None:
            model, tokenizer = loaded_mlx
            load_seconds = 0.0
        else:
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
        return {
            "status": "passed",
            "provider": provider,
            "model": model_id,
            "load_seconds": round(load_seconds, 2),
            "gen_seconds": round(gen_seconds, 2),
            "output_tokens": output_tokens,
            "measured_tps": round(measured_tps, 2),
            "hf_cache_dir": str(hf_cache),
            "output": output.strip(),
        }

    if provider == "ollama":
        url = (base_url or DEFAULT_OLLAMA_URL).rstrip("/") + "/api/generate"
        t0 = time.perf_counter()
        try:
            resp = _http_post_json(
                url,
                {
                    "model": model_id,
                    "prompt": prompt,
                    "stream": False,
                    "options": {"num_predict": max_tokens},
                },
            )
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            return {
                "status": "failed",
                "provider": provider,
                "model": model_id,
                "base_url": url,
                "reason": f"Ollama request failed: {exc}",
            }
        elapsed = time.perf_counter() - t0
        output = str(resp.get("response", "")).strip()
        eval_count = int(resp.get("eval_count") or len(output.split()))
        eval_duration_ns = resp.get("eval_duration")
        if eval_duration_ns:
            gen_seconds = float(eval_duration_ns) / 1e9
        else:
            gen_seconds = elapsed
        measured_tps = eval_count / gen_seconds if gen_seconds > 0 else 0.0
        return {
            "status": "passed",
            "provider": provider,
            "model": model_id,
            "base_url": base_url or DEFAULT_OLLAMA_URL,
            "load_seconds": round(float(resp.get("load_duration") or 0) / 1e9, 2),
            "gen_seconds": round(gen_seconds, 2),
            "output_tokens": eval_count,
            "measured_tps": round(measured_tps, 2),
            "output": output,
        }

    if provider == "openai_compat":
        endpoint = (base_url or DEFAULT_OPENAI_BASE_URL).rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            url = endpoint + "/chat/completions"
        else:
            url = endpoint
        api_key = os.environ.get(api_key_env, "")
        headers: dict[str, str] = {}
        is_local = any(host in endpoint for host in ("127.0.0.1", "localhost"))
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        elif not is_local:
            return {
                "status": "failed",
                "provider": provider,
                "model": model_id,
                "base_url": endpoint,
                "reason": f"Missing API key environment variable: {api_key_env}",
            }
        t0 = time.perf_counter()
        try:
            resp = _http_post_json(
                url,
                {
                    "model": model_id,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": max_tokens,
                },
                headers=headers,
            )
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            return {
                "status": "failed",
                "provider": provider,
                "model": model_id,
                "base_url": endpoint,
                "reason": f"OpenAI-compatible request failed: {exc}",
            }
        gen_seconds = time.perf_counter() - t0
        choices = resp.get("choices") or []
        content = ""
        if choices:
            content = str((choices[0].get("message") or {}).get("content", "")).strip()
        usage = resp.get("usage") or {}
        output_tokens = int(usage.get("completion_tokens") or len(content.split()))
        measured_tps = output_tokens / gen_seconds if gen_seconds > 0 else 0.0
        return {
            "status": "passed",
            "provider": provider,
            "model": model_id,
            "base_url": endpoint,
            "load_seconds": 0.0,
            "gen_seconds": round(gen_seconds, 2),
            "output_tokens": output_tokens,
            "measured_tps": round(measured_tps, 2),
            "output": content,
        }

    return {
        "status": "failed",
        "provider": provider,
        "model": model_id,
        "reason": f"Unsupported provider {provider!r}. Choose from: {', '.join(SUPPORTED_PROVIDERS)}",
    }


def run_llmfit_check(policy: dict[str, Any]) -> dict[str, Any]:
    """Evaluate the configured model against `llmfit` policy thresholds."""
    if not shutil.which("llmfit"):
        return {
            "status": "skipped",
            "reason": "llmfit binary not found on PATH",
        }

    model_query = policy.get("llmfit_model_query") or policy.get("model") or DEFAULT_MODEL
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


def run_smoke_test(
    policy: dict[str, Any],
    sandbox_dir: Path,
    target: dict[str, Any],
) -> dict[str, Any]:
    """Run a single-prompt smoke test and enforce min_measured_tps."""
    smoke_cfg = policy.get("smoke_test", {})
    prompt = smoke_cfg.get(
        "prompt",
        "Prove in Lean 4: theorem add_comm_ex (a b : Nat) : a + b = b + a := by",
    )
    max_tokens = int(smoke_cfg.get("max_tokens", 128))
    min_tps = float(smoke_cfg.get("min_measured_tps", 0.0))

    res = run_provider_inference(
        provider=target["provider"],
        model_id=target["model"],
        prompt=prompt,
        max_tokens=max_tokens,
        sandbox_dir=sandbox_dir,
        base_url=target.get("base_url"),
        api_key_env=target.get("api_key_env", DEFAULT_API_KEY_ENV),
    )
    if res["status"] != "passed":
        return res

    passed = res["output_tokens"] > 0 and res["measured_tps"] >= min_tps
    out = dict(res)
    out["status"] = "passed" if passed else "failed"
    out["min_measured_tps"] = min_tps
    out["output_preview"] = out.pop("output", "")[:600]
    return out


def format_step_summary(report: dict[str, Any]) -> str:
    """Format a concise Markdown summary suitable for $GITHUB_STEP_SUMMARY."""
    status_icon = "PASS" if report.get("overall_status") == "passed" else "FAIL"
    lines = [
        f"## proofgate Result: **{status_icon}**",
        "",
        f"- **Provider:** `{report.get('provider', DEFAULT_PROVIDER)}`",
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

    smoke = report.get("smoke_test") or report.get("mlx_smoke_test")
    if smoke:
        prov = str(smoke.get("provider") or report.get("provider") or DEFAULT_PROVIDER).upper()
        lines.extend(["", f"### Smoke Test ({prov}): `{smoke['status'].upper()}`"])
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
        description="CI/CD hardware-fit and swappable provider smoke-test gate."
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
        help="Force-enable the inference smoke test.",
    )
    parser.add_argument(
        "--skip-llmfit",
        action="store_true",
        help="Skip the llmfit catalog policy gate.",
    )
    parser.add_argument(
        "--provider",
        type=str,
        choices=SUPPORTED_PROVIDERS,
        default=None,
        help="Override inference provider (default: PROOFGATE_PROVIDER, policy, or 'mlx').",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override target model ID (default: PROOFGATE_MODEL, policy, or DeepSeek-Prover-V2-7B-4bit).",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=None,
        help="Override base URL for ollama or openai_compat providers.",
    )
    parser.add_argument(
        "--api-key-env",
        type=str,
        default=None,
        help="Environment variable name holding the API key for openai_compat.",
    )
    parser.add_argument(
        "--sandbox-dir",
        type=Path,
        default=Path(".sandbox-prover-v2"),
        help="Isolated directory for HF model cache during MLX smoke tests.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path("reports/llm-gate-report.json"),
        help="Path to write the JSON CI report.",
    )
    args = parser.parse_args()

    policy = json.loads(args.policy.read_text())
    target = resolve_target(
        policy,
        provider=args.provider,
        model=args.model,
        base_url=args.base_url,
        api_key_env=args.api_key_env,
    )

    report: dict[str, Any] = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "policy": str(args.policy),
        "provider": target["provider"],
        "target_model": target["model"],
        "llmfit_gate": None,
        "smoke_test": None,
    }

    failed = False
    if not args.skip_llmfit:
        llmfit_res = run_llmfit_check(policy)
        report["llmfit_gate"] = llmfit_res
        if llmfit_res["status"] == "failed":
            failed = True

    run_smoke = args.smoke_test or policy.get("smoke_test", {}).get("enabled", False)
    if run_smoke:
        smoke_res = run_smoke_test(policy, args.sandbox_dir.resolve(), target)
        report["smoke_test"] = smoke_res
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
