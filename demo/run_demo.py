#!/usr/bin/env python3
"""Run the proofgate email-validation demo (PASS vs FAIL) with any configured provider.

Stages per candidate file:
  1. Deterministic contract checks against required email invariants.
  2. Optional model analysis via `scripts/check_llm_fit.py`'s swappable provider
     layer (`mlx` default, `ollama`, or `openai_compat`).
  3. Writes reproducible evidence to `demo/evidence/` (JSON + Markdown report).

Exit code:
  0 if a single --target passes, or when running --all (comparison demo) and
    expected outcomes match (good=PASS, bad=FAIL).
  1 otherwise.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "scripts"))

from check_llm_fit import (  # noqa: E402
    SUPPORTED_PROVIDERS,
    resolve_target,
    run_provider_inference,
)

TEST_CASES: list[tuple[str, bool]] = [
    ("alice@example.com", True),
    ("alice.smith+tag@sub.example.org", True),
    ("", False),
    ("@", False),
    ("alice@", False),
    ("@example.com", False),
    ("alice@localhost", False),
    ("alice@example..com", False),
    ("alice@.example.com", False),
    ("alice smith@example.com", False),
    ("a@b@c.com", False),
    ("alice@example.c", False),
]


def load_validator(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not import {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.is_valid_email


def run_contract_checks(target: Path) -> dict[str, Any]:
    fn = load_validator(target)
    results = []
    for value, expected in TEST_CASES:
        actual = bool(fn(value))
        results.append(
            {
                "input": value,
                "expected": expected,
                "actual": actual,
                "passed": actual == expected,
            }
        )
    passed_count = sum(1 for r in results if r["passed"])
    return {
        "total": len(results),
        "passed_count": passed_count,
        "failed_count": len(results) - passed_count,
        "status": "PASS" if passed_count == len(results) else "FAIL",
        "cases": results,
    }


def build_model_prompt(target: Path, code: str, contract: dict[str, Any]) -> str:
    failed_inputs = [
        f"- {r['input']!r}: expected {r['expected']}, got {r['actual']}"
        for r in contract["cases"]
        if not r["passed"]
    ]
    failures_text = "\n".join(failed_inputs) if failed_inputs else "None (all contract checks passed)."
    return (
        "You are a formal verification assistant in an enterprise CI/CD gate called proofgate.\n"
        f"File: {target.name}\n"
        "Code:\n"
        "```python\n"
        f"{code.strip()}\n"
        "```\n"
        f"Contract test status: {contract['status']} ({contract['passed_count']}/{contract['total']})\n"
        f"Failing edge cases:\n{failures_text}\n\n"
        "Respond concisely with:\n"
        "1. GATE VERDICT: PASS or FAIL\n"
        "2. One-sentence reason referencing the email invariant(s)\n"
        "3. A short Lean 4 theorem signature stating the exact email invariant that holds or fails.\n"
    )


def write_markdown_summary(evidence: dict[str, Any], out_path: Path) -> None:
    lines = [
        "# proofgate Demo Evidence: Email Validation Gate",
        "",
        f"- **Timestamp (UTC):** `{evidence['timestamp_utc']}`",
        f"- **Provider:** `{evidence['provider']}`",
        f"- **Model:** `{evidence['model']}`",
        f"- **Model load time:** `{evidence['load_seconds']} s`",
        f"- **Overall demo check:** `{evidence['overall_status']}`",
        "",
        "| File | Contract Tests | Gate Status | Model Output Tokens | Speed |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in evidence["targets"]:
        c = item["contract"]
        m = item["model_analysis"]
        tok_cell = str(m["output_tokens"]) if m and "output_tokens" in m else "skipped"
        tps_cell = f"{m['measured_tps']} tok/s" if m and "measured_tps" in m else "skipped"
        lines.append(
            f"| `{item['file']}` | {c['passed_count']}/{c['total']} | **{item['gate_status']}** | {tok_cell} | {tps_cell} |"
        )
    for item in evidence["targets"]:
        c = item["contract"]
        m = item["model_analysis"]
        lines.extend(
            [
                "",
                f"## `{item['file']}` — **{item['gate_status']}**",
                "",
                "### Failing Contract Cases",
            ]
        )
        failed = [r for r in c["cases"] if not r["passed"]]
        if not failed:
            lines.append("- None — all 12 edge cases passed.")
        else:
            for r in failed:
                lines.append(
                    f"- `{r['input']!r}` → expected `{r['expected']}`, got `{r['actual']}`"
                )
        if m and m.get("status") == "passed":
            lines.extend(
                [
                    "",
                    f"### Model Output (`{m['measured_tps']} tok/s`, `{m['gen_seconds']} s`)",
                    "",
                    "````text",
                    m["output"],
                    "````",
                ]
            )
        elif m and m.get("reason"):
            lines.extend(["", f"### Model Error", f"- {m['reason']}"])
    out_path.write_text("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run proofgate email validation demo.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="Run both good and bad examples.")
    group.add_argument("--target", type=Path, help="Run gate against a single validator file.")
    parser.add_argument(
        "--provider",
        type=str,
        choices=SUPPORTED_PROVIDERS,
        default=None,
        help="Inference provider (default: PROOFGATE_PROVIDER or 'mlx').",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Model ID (default: PROOFGATE_MODEL or 'mlx-community/DeepSeek-Prover-V2-7B-4bit').",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=None,
        help="Base URL for ollama or openai_compat providers.",
    )
    parser.add_argument(
        "--api-key-env",
        type=str,
        default=None,
        help="Env var holding the API key for openai_compat.",
    )
    parser.add_argument(
        "--sandbox-dir",
        type=Path,
        default=Path(".sandbox-prover-v2"),
        help="Isolated sandbox directory containing .hf_cache (mlx only).",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=320,
        help="Max tokens to generate per target.",
    )
    parser.add_argument(
        "--contract-only",
        action="store_true",
        help="Run only deterministic contract checks (skip model inference).",
    )
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        default=Path("demo/evidence"),
        help="Directory to write JSON and Markdown evidence.",
    )
    args = parser.parse_args()

    resolved = resolve_target(
        None,
        provider=args.provider,
        model=args.model,
        base_url=args.base_url,
        api_key_env=args.api_key_env,
    )

    targets = (
        [Path("demo/good_email_validator.py"), Path("demo/bad_email_validator.py")]
        if args.all
        else [args.target]
    )

    loaded_mlx = None
    load_seconds = 0.0
    if not args.contract_only and resolved["provider"] == "mlx":
        hf_cache = args.sandbox_dir.resolve() / ".hf_cache"
        hf_cache.mkdir(parents=True, exist_ok=True)
        os.environ["HF_HOME"] = str(hf_cache)
        os.environ["HF_HUB_CACHE"] = str(hf_cache / "hub")
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        from mlx_lm import load

        t_load = time.perf_counter()
        loaded_mlx = load(resolved["model"])
        load_seconds = round(time.perf_counter() - t_load, 2)

    results = []
    for target in targets:
        code = target.read_text()
        contract = run_contract_checks(target)
        model_analysis = None
        if not args.contract_only:
            prompt = build_model_prompt(target, code, contract)
            model_analysis = run_provider_inference(
                provider=resolved["provider"],
                model_id=resolved["model"],
                prompt=prompt,
                max_tokens=args.max_tokens,
                sandbox_dir=args.sandbox_dir,
                base_url=resolved["base_url"],
                api_key_env=resolved["api_key_env"],
                loaded_mlx=loaded_mlx,
            )
            model_analysis["prompt"] = prompt
        results.append(
            {
                "file": str(target),
                "gate_status": contract["status"],
                "contract": contract,
                "model_analysis": model_analysis,
            }
        )

    if args.all:
        expected = {"PASS", "FAIL"}
        actual = {r["gate_status"] for r in results}
        overall_ok = actual == expected
        exit_code = 0 if overall_ok else 1
        overall_status = "PASS (expected good=PASS and bad=FAIL)" if overall_ok else "UNEXPECTED"
    else:
        overall_ok = results[0]["gate_status"] == "PASS"
        exit_code = 0 if overall_ok else 1
        overall_status = results[0]["gate_status"]

    evidence = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "provider": resolved["provider"],
        "model": resolved["model"],
        "load_seconds": load_seconds,
        "overall_status": overall_status,
        "targets": results,
    }

    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.evidence_dir / "email-validation-evidence.json"
    md_path = args.evidence_dir / "EVIDENCE.md"
    json_path.write_text(json.dumps(evidence, indent=2) + "\n")
    write_markdown_summary(evidence, md_path)

    if args.contract_only:
        print("Contract-only mode (model inference skipped)")
    else:
        print(f"Provider: {resolved['provider']} | Model: {resolved['model']} (load {load_seconds}s)")
    for r in results:
        c = r["contract"]
        m = r["model_analysis"]
        speed = f", {m['measured_tps']} tok/s" if m and "measured_tps" in m else ""
        print(f"  [{r['gate_status']}] {r['file']} ({c['passed_count']}/{c['total']} tests{speed})")
    print(f"Evidence written to:\n  - {json_path}\n  - {md_path}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
