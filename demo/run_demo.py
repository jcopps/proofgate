#!/usr/bin/env python3
"""Run the 3-stage proofgate email-validation demo end-to-end.

Stages per candidate file:
  1. Deterministic contract checks against required email invariants.
  2. Optional open-source prover LLM analysis via `scripts/check_llm_fit.py`
     (`mlx` default, `ollama`, or `openai_compat`).
  3. Lean 4 verification via `scripts/verify_lean.py`:
       - Checks the companion formal spec (`demo/lean/*_email_spec.lean`),
         rejecting `sorry` / `admit` / `axiom` / `unsafe` and running the
         Lean 4 kernel whenever `lean` is available.
       - Also scans any fenced ```` ```lean4 ```` blocks returned by the LLM.

Writes reproducible evidence to `demo/evidence/` (JSON + Markdown report).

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
from verify_lean import (  # noqa: E402
    extract_lean_blocks,
    repair_lean_proof,
    verify_lean_file,
    verify_markdown_lean_blocks,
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

COMPANION_LEAN_SPECS: dict[str, Path] = {
    "good_email_validator.py": Path("demo/lean/good_email_spec.lean"),
    "bad_email_validator.py": Path("demo/lean/bad_email_spec.lean"),
}


def find_sandbox_lean(sandbox_dir: Path) -> str | None:
    """Auto-detect an isolated Lean 4 binary inside `.sandbox-prover-v2/.lean4/`."""
    lean_root = sandbox_dir.resolve() / ".lean4"
    if not lean_root.exists():
        return None
    matches = sorted(lean_root.glob("lean-*/bin/lean"))
    return str(matches[-1]) if matches else None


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


def compute_gate_status(
    contract: dict[str, Any],
    lean_spec: dict[str, Any] | None,
) -> str:
    """Hard gate: both contract checks and companion Lean spec must pass (or skip cleanly)."""
    if contract["status"] != "PASS":
        return "FAIL"
    if lean_spec and lean_spec["status"] == "failed":
        return "FAIL"
    return "PASS"


def write_markdown_summary(evidence: dict[str, Any], out_path: Path) -> None:
    lines = [
        "# proofgate Demo Evidence: Email Validation Gate (3-Stage Pipeline)",
        "",
        f"- **Timestamp (UTC):** `{evidence['timestamp_utc']}`",
        f"- **Provider:** `{evidence['provider']}`",
        f"- **Model:** `{evidence['model']}`",
        f"- **Model load time:** `{evidence['load_seconds']} s`",
        f"- **Overall demo check:** `{evidence['overall_status']}`",
        "",
        "| File | Stage 1: Contract | Stage 2: Prover LLM | Stage 3: Lean 4 Spec | Gate Status |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in evidence["targets"]:
        c = item["contract"]
        m = item["model_analysis"]
        ls = item.get("lean_spec")
        llm_cell = f"{m['measured_tps']} tok/s" if m and "measured_tps" in m else "skipped"
        if ls:
            kernel_note = " (kernel)" if ls.get("kernel_checked") else " (static)"
            lean_cell = f"`{ls['status'].upper()}`{kernel_note}"
        else:
            lean_cell = "skipped"
        lines.append(
            f"| `{item['file']}` | {c['passed_count']}/{c['total']} | {llm_cell} | {lean_cell} | **{item['gate_status']}** |"
        )
    for item in evidence["targets"]:
        c = item["contract"]
        m = item["model_analysis"]
        ls = item.get("lean_spec")
        lm = item.get("lean_model_blocks")
        lines.extend(
            [
                "",
                f"## `{item['file']}` — **{item['gate_status']}**",
                "",
                "### Stage 1: Failing Contract Cases",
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
                    f"### Stage 2: Prover LLM Output (`{m['measured_tps']} tok/s`, `{m['gen_seconds']} s`)",
                    "",
                    "````text",
                    m["output"],
                    "````",
                ]
            )
        elif m and m.get("reason"):
            lines.extend(["", "### Stage 2: Prover LLM Error", f"- {m['reason']}"])

        if ls:
            lines.extend(
                [
                    "",
                    f"### Stage 3: Lean 4 Spec Verification — `{ls['status'].upper()}`",
                    f"- **Spec file:** `{ls['source']}`",
                    f"- **Kernel checked:** `{ls.get('kernel_checked', False)}`",
                ]
            )
            if ls.get("elapsed_seconds") is not None:
                lines.append(f"- **Compile time:** `{ls['elapsed_seconds']} s`")
            if ls.get("forbidden_tokens"):
                lines.append(f"- **Forbidden tokens:** `{', '.join(ls['forbidden_tokens'])}`")
            if ls.get("reason"):
                lines.append(f"- **Detail:** {ls['reason']}")
        if lm and lm.get("blocks_found", 0) > 0:
            lines.extend(
                [
                    "",
                    f"#### LLM-Generated Lean 4 Block Check — `{lm['status'].upper()}`",
                ]
            )
            for blk in lm.get("results", []):
                detail = blk.get("reason") or (blk.get("final_result") or {}).get("reason") or "passed"
                repair_note = ""
                if blk.get("attempts_count"):
                    repair_note = f" (attempts={blk['attempts_count']}, repaired={blk.get('repaired', False)})"
                lines.append(f"- `{blk['source']}`: `{blk['status'].upper()}`{repair_note} — {detail}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run proofgate 3-stage email validation demo.")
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
        help="Isolated sandbox directory containing .hf_cache and optional .lean4.",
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
        help="Skip prover LLM inference (still runs Stage 1 contracts and Stage 3 Lean checks).",
    )
    parser.add_argument(
        "--skip-lean",
        action="store_true",
        help="Skip Stage 3 Lean 4 verification.",
    )
    parser.add_argument(
        "--lean-bin",
        type=str,
        default=None,
        help="Explicit path to the `lean` executable (auto-detects sandbox .lean4 if present).",
    )
    parser.add_argument(
        "--require-lean",
        action="store_true",
        help="Fail Stage 3 if `lean` binary is not installed.",
    )
    parser.add_argument(
        "--repair-retries",
        type=int,
        default=0,
        help="Closed-loop Lean 4 proof repair retries (1-3 recommended) for LLM-generated blocks.",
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
    lean_bin = args.lean_bin or find_sandbox_lean(args.sandbox_dir)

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
        code = target.read_text(encoding="utf-8")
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

        lean_spec = None
        lean_model_blocks = None
        if not args.skip_lean:
            spec_path = COMPANION_LEAN_SPECS.get(target.name)
            if spec_path and spec_path.exists():
                lean_spec = verify_lean_file(
                    spec_path,
                    lean_bin=lean_bin,
                    require_lean=args.require_lean,
                )
            if model_analysis and model_analysis.get("status") == "passed":
                if args.repair_retries > 0:
                    blocks = extract_lean_blocks(model_analysis.get("output", ""))
                    if blocks:
                        def _repair_gen(repair_prompt: str) -> dict[str, Any]:
                            return run_provider_inference(
                                provider=resolved["provider"],
                                model_id=resolved["model"],
                                prompt=repair_prompt,
                                max_tokens=args.max_tokens,
                                sandbox_dir=args.sandbox_dir,
                                base_url=resolved["base_url"],
                                api_key_env=resolved["api_key_env"],
                                loaded_mlx=loaded_mlx,
                            )

                        repaired = [
                            repair_lean_proof(
                                blk,
                                _repair_gen,
                                label=f"{target.name}:llm#block-{idx}",
                                lean_bin=lean_bin,
                                require_lean=args.require_lean,
                                max_retries=args.repair_retries,
                            )
                            for idx, blk in enumerate(blocks, start=1)
                        ]
                        if any(r["status"] == "failed" for r in repaired):
                            b_status = "failed"
                        elif any(r["status"] == "passed" for r in repaired):
                            b_status = "passed"
                        else:
                            b_status = "skipped"
                        lean_model_blocks = {
                            "status": b_status,
                            "source": f"{target.name}:llm",
                            "blocks_found": len(blocks),
                            "results": repaired,
                        }
                    else:
                        lean_model_blocks = {
                            "status": "skipped",
                            "source": f"{target.name}:llm",
                            "blocks_found": 0,
                            "results": [],
                            "reason": "No fenced ```lean4 / ```lean blocks found in text",
                        }
                else:
                    lean_model_blocks = verify_markdown_lean_blocks(
                        model_analysis.get("output", ""),
                        label=f"{target.name}:llm",
                        lean_bin=lean_bin,
                        require_lean=args.require_lean,
                    )

        gate_status = compute_gate_status(contract, lean_spec)
        results.append(
            {
                "file": str(target),
                "gate_status": gate_status,
                "contract": contract,
                "model_analysis": model_analysis,
                "lean_spec": lean_spec,
                "lean_model_blocks": lean_model_blocks,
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
    json_path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    write_markdown_summary(evidence, md_path)

    if args.contract_only:
        print("Contract + Lean mode (model inference skipped)")
    else:
        print(f"Provider: {resolved['provider']} | Model: {resolved['model']} (load {load_seconds}s)")
    for r in results:
        c = r["contract"]
        m = r["model_analysis"]
        ls = r["lean_spec"]
        speed = f", {m['measured_tps']} tok/s" if m and "measured_tps" in m else ""
        lean_tag = f", lean={ls['status']}" if ls else ""
        print(f"  [{r['gate_status']}] {r['file']} ({c['passed_count']}/{c['total']} tests{speed}{lean_tag})")
    print(f"Evidence written to:\n  - {json_path}\n  - {md_path}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
