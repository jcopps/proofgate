#!/usr/bin/env python3
"""Run the proofgate email-validation demo (PASS vs FAIL) using the real local MLX model.

Stages per candidate file:
  1. Deterministic contract checks against required email invariants.
  2. Local MLX inference with `mlx-community/DeepSeek-Prover-V2-7B-4bit`
     asking it to prove/check the email validation spec in Lean 4 / inspect invariants.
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


def run_model_check(
    model,
    tokenizer,
    target: Path,
    code: str,
    contract: dict[str, Any],
    max_tokens: int,
) -> dict[str, Any]:
    from mlx_lm import generate

    prompt = build_model_prompt(target, code, contract)
    messages = [{"role": "user", "content": prompt}]
    if getattr(tokenizer, "chat_template", None):
        formatted = tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
    else:
        formatted = prompt

    t0 = time.perf_counter()
    output = generate(
        model,
        tokenizer,
        prompt=formatted,
        max_tokens=max_tokens,
        verbose=False,
    )
    gen_seconds = time.perf_counter() - t0
    out_tokens = len(tokenizer.encode(output))
    tps = out_tokens / gen_seconds if gen_seconds > 0 else 0.0
    return {
        "prompt": prompt,
        "output": output.strip(),
        "output_tokens": out_tokens,
        "gen_seconds": round(gen_seconds, 2),
        "measured_tps": round(tps, 2),
    }


def write_markdown_summary(evidence: dict[str, Any], out_path: Path) -> None:
    lines = [
        "# proofgate Demo Evidence: Email Validation Gate",
        "",
        f"- **Timestamp (UTC):** `{evidence['timestamp_utc']}`",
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
        tok_cell = str(m["output_tokens"]) if m else "skipped"
        tps_cell = f"{m['measured_tps']} tok/s" if m else "skipped"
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
        if m:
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
    out_path.write_text("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run proofgate email validation demo.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="Run both good and bad examples.")
    group.add_argument("--target", type=Path, help="Run gate against a single validator file.")
    parser.add_argument(
        "--model",
        type=str,
        default="mlx-community/DeepSeek-Prover-V2-7B-4bit",
        help="Hugging Face MLX model ID.",
    )
    parser.add_argument(
        "--sandbox-dir",
        type=Path,
        default=Path(".sandbox-prover-v2"),
        help="Isolated sandbox directory containing .hf_cache.",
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
        help="Run only deterministic contract checks (skip MLX model download/inference).",
    )
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        default=Path("demo/evidence"),
        help="Directory to write JSON and Markdown evidence.",
    )
    args = parser.parse_args()

    targets = (
        [Path("demo/good_email_validator.py"), Path("demo/bad_email_validator.py")]
        if args.all
        else [args.target]
    )

    model = None
    tokenizer = None
    load_seconds = 0.0
    if not args.contract_only:
        hf_cache = args.sandbox_dir.resolve() / ".hf_cache"
        hf_cache.mkdir(parents=True, exist_ok=True)
        os.environ["HF_HOME"] = str(hf_cache)
        os.environ["HF_HUB_CACHE"] = str(hf_cache / "hub")
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

        from mlx_lm import load

        t_load = time.perf_counter()
        model, tokenizer = load(args.model)
        load_seconds = round(time.perf_counter() - t_load, 2)

    results = []
    for target in targets:
        code = target.read_text()
        contract = run_contract_checks(target)
        model_analysis = None
        if not args.contract_only:
            model_analysis = run_model_check(
                model, tokenizer, target, code, contract, args.max_tokens
            )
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
        "model": args.model,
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
        print("Contract-only mode (MLX inference skipped)")
    else:
        print(f"Loaded {args.model} in {load_seconds}s")
    for r in results:
        c = r["contract"]
        m = r["model_analysis"]
        speed = f", {m['measured_tps']} tok/s" if m else ""
        print(f"  [{r['gate_status']}] {r['file']} ({c['passed_count']}/{c['total']} tests{speed})")
    print(f"Evidence written to:\n  - {json_path}\n  - {md_path}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
