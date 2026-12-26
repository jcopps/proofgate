#!/usr/bin/env python3
"""Lean 4 proof-hole scanner and optional Lean 4 kernel verifier for proofgate.

Checks Lean 4 code (from a `.lean` file or extracted from ```` ```lean4 ```` /
```` ```lean ```` fenced blocks inside model output):
  1. Static soundness checks: rejects forbidden placeholders and bypasses
     (`sorry`, `admit`, `axiom`, `unsafe`, `implemented_by`, `extern`) outside
     comments and string literals.
  2. Kernel verification: when `lean` is available on PATH (or via `--lean-bin`),
     runs the Lean 4 compiler against the code and verifies exit code 0 with no
     unverified proof holes.

Stdlib-only. Exits 0 on `passed` (or `skipped` when `lean` is absent and
`--require-lean` is not set), 1 on `failed`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

FENCE_RE = re.compile(r"```(?:lean4|lean)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)

FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sorry", re.compile(r"\bsorry\b")),
    ("admit", re.compile(r"\badmit\b")),
    ("native_decide", re.compile(r"\bnative_decide\b")),
    ("axiom", re.compile(r"^\s*axiom\b", re.MULTILINE)),
    ("unsafe", re.compile(r"^\s*unsafe\b", re.MULTILINE)),
    ("implemented_by", re.compile(r"\bimplemented_by\b")),
    ("extern", re.compile(r"@\[\s*extern\b")),
)


def extract_lean_blocks(text: str) -> list[str]:
    """Extract fenced ```lean4 / ```lean code blocks from markdown/text."""
    return [block.strip() for block in FENCE_RE.findall(text) if block.strip()]


def strip_lean_comments_and_strings(source: str) -> str:
    """Remove Lean line/block comments and string literals to reduce false positives."""
    out: list[str] = []
    i = 0
    n = len(source)
    block_depth = 0
    in_string = False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if block_depth > 0:
            if ch == "/" and nxt == "-":
                block_depth += 1
                i += 2
            elif ch == "-" and nxt == "/":
                block_depth -= 1
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
            continue

        if in_string:
            if ch == "\\" and i + 1 < n:
                i += 2
            elif ch == '"':
                in_string = False
                out.append('""')
                i += 1
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
            continue

        if ch == "-" and nxt == "-":
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "-":
            block_depth = 1
            i += 2
            continue
        if ch == '"':
            in_string = True
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def find_forbidden_tokens(source: str) -> list[str]:
    """Return sorted list of forbidden proof-bypass tokens found in Lean source."""
    cleaned = strip_lean_comments_and_strings(source)
    found: list[str] = []
    for label, pattern in FORBIDDEN_PATTERNS:
        if pattern.search(cleaned):
            found.append(label)
    return found


def resolve_lean_bin(lean_bin: str | None = None) -> str | None:
    """Locate the `lean` executable (explicit path, env var, or PATH)."""
    candidate = lean_bin or os.environ.get("LEAN_BIN")
    if candidate:
        return candidate if Path(candidate).exists() else None
    return shutil.which("lean")


def _display_path(executable: str) -> str:
    """Avoid leaking absolute user home directories in committed JSON reports."""
    p = Path(executable)
    try:
        return str(p.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return p.name


def verify_lean_source(
    source: str,
    *,
    label: str = "inline.lean",
    lean_bin: str | None = None,
    require_lean: bool = False,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    """Run forbidden-token scan and optional Lean 4 kernel check on Lean source."""
    forbidden = find_forbidden_tokens(source)
    if forbidden:
        return {
            "status": "failed",
            "source": label,
            "kernel_checked": False,
            "forbidden_tokens": forbidden,
            "reason": f"Rejected unverified/unsafe Lean token(s): {', '.join(forbidden)}",
        }

    resolved_lean = resolve_lean_bin(lean_bin)
    if not resolved_lean:
        if require_lean:
            return {
                "status": "failed",
                "source": label,
                "kernel_checked": False,
                "forbidden_tokens": [],
                "reason": "lean binary not found (required by --require-lean)",
            }
        return {
            "status": "skipped",
            "source": label,
            "kernel_checked": False,
            "forbidden_tokens": [],
            "reason": "Static checks passed; lean binary not found on PATH for kernel verification",
        }

    with tempfile.TemporaryDirectory(prefix="proofgate-lean-") as tmp:
        lean_file = Path(tmp) / "Check.lean"
        lean_file.write_text(source, encoding="utf-8")
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [resolved_lean, str(lean_file)],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return {
                "status": "failed",
                "source": label,
                "kernel_checked": True,
                "forbidden_tokens": [],
                "lean_bin": _display_path(resolved_lean),
                "reason": f"lean timed out after {timeout_seconds}s",
            }
        elapsed = round(time.perf_counter() - t0, 2)

    combined = (proc.stdout + "\n" + proc.stderr).strip()
    if proc.returncode != 0:
        return {
            "status": "failed",
            "source": label,
            "kernel_checked": True,
            "forbidden_tokens": [],
            "lean_bin": _display_path(resolved_lean),
            "exit_code": proc.returncode,
            "elapsed_seconds": elapsed,
            "compiler_output": combined[:2000],
            "reason": f"lean exited with code {proc.returncode}",
        }

    # Treat warning about declaration using 'sorry' as failure even if exit 0.
    if "declaration uses 'sorry'" in combined.lower():
        return {
            "status": "failed",
            "source": label,
            "kernel_checked": True,
            "forbidden_tokens": ["sorry"],
            "lean_bin": _display_path(resolved_lean),
            "exit_code": proc.returncode,
            "elapsed_seconds": elapsed,
            "compiler_output": combined[:2000],
            "reason": "lean reported declaration uses 'sorry'",
        }

    return {
        "status": "passed",
        "source": label,
        "kernel_checked": True,
        "forbidden_tokens": [],
        "lean_bin": _display_path(resolved_lean),
        "exit_code": 0,
        "elapsed_seconds": elapsed,
        "compiler_output": combined[:2000],
    }


def extract_repair_candidate(model_output: str) -> str:
    """Extract the Lean 4 candidate proof from an LLM repair response."""
    blocks = extract_lean_blocks(model_output)
    if blocks:
        return blocks[-1]
    stripped = model_output.strip()
    if any(kw in stripped for kw in ("theorem ", "lemma ", "def ", "example ", "import ")):
        return stripped
    return ""


def build_repair_prompt(
    source: str,
    verification: dict[str, Any],
    *,
    attempt: int,
    max_retries: int,
) -> str:
    """Build a focused prompt feeding Lean 4 static/compiler errors back to the prover LLM."""
    issues: list[str] = []
    if verification.get("forbidden_tokens"):
        issues.append(
            "Forbidden proof-bypass token(s) rejected: "
            + ", ".join(verification["forbidden_tokens"])
        )
    if verification.get("compiler_output"):
        issues.append(f"Lean 4 compiler output:\n{verification['compiler_output']}")
    elif verification.get("reason"):
        issues.append(f"Verification failure: {verification['reason']}")
    error_block = "\n\n".join(issues) or "Unknown Lean 4 verification error."

    return (
        f"You are repairing a Lean 4 proof in proofgate (repair attempt {attempt}/{max_retries}).\n"
        "The previous Lean 4 code failed verification:\n\n"
        "```lean4\n"
        f"{source.strip()}\n"
        "```\n\n"
        f"{error_block}\n\n"
        "Fix the proof so it compiles cleanly under Lean 4 (no Mathlib imports required unless already present) "
        "with ZERO `sorry`, `admit`, `native_decide`, `axiom`, `unsafe`, `implemented_by`, or `@[extern]`.\n"
        "Respond with a single corrected ```lean4 ... ``` code block."
    )


def repair_lean_proof(
    source: str,
    generate_fn: Callable[[str], dict[str, Any]],
    *,
    label: str = "inline.lean",
    lean_bin: str | None = None,
    require_lean: bool = False,
    timeout_seconds: int = 60,
    max_retries: int = 3,
) -> dict[str, Any]:
    """Closed-loop Lean 4 proof repair: feed verifier/compiler errors back to the LLM.

    Runs the initial verification, then for up to `max_retries` rounds sends the
    exact forbidden-token / `lean` compiler diagnostics to `generate_fn(prompt)`
    and re-verifies the repaired candidate until it passes or retries are exhausted.
    """
    current_source = source
    attempts: list[dict[str, Any]] = []
    retries_limit = max(0, int(max_retries))
    last_res: dict[str, Any] | None = None

    for attempt_idx in range(retries_limit + 1):
        res = verify_lean_source(
            current_source,
            label=f"{label}#attempt-{attempt_idx}" if attempt_idx > 0 else label,
            lean_bin=lean_bin,
            require_lean=require_lean,
            timeout_seconds=timeout_seconds,
        )
        last_res = res
        attempts.append(
            {
                "attempt": attempt_idx,
                "status": res["status"],
                "kernel_checked": res.get("kernel_checked", False),
                "forbidden_tokens": res.get("forbidden_tokens", []),
                "elapsed_seconds": res.get("elapsed_seconds"),
                "reason": res.get("reason"),
                "compiler_output": res.get("compiler_output", ""),
            }
        )

        if res["status"] in ("passed", "skipped"):
            return {
                "status": res["status"],
                "source": label,
                "repaired": attempt_idx > 0,
                "attempts_count": attempt_idx + 1,
                "max_retries": retries_limit,
                "final_source": current_source,
                "final_result": res,
                "attempts": attempts,
            }

        if attempt_idx >= retries_limit:
            break

        repair_prompt = build_repair_prompt(
            current_source,
            res,
            attempt=attempt_idx + 1,
            max_retries=retries_limit,
        )
        llm_res = generate_fn(repair_prompt)
        if llm_res.get("status") != "passed":
            attempts[-1]["repair_error"] = llm_res.get("reason", "LLM repair call failed")
            break

        candidate = extract_repair_candidate(str(llm_res.get("output", "")))
        if not candidate:
            attempts[-1]["repair_error"] = "LLM repair response contained no Lean 4 code"
            break
        current_source = candidate

    final_res = last_res or verify_lean_source(
        current_source,
        label=label,
        lean_bin=lean_bin,
        require_lean=require_lean,
        timeout_seconds=timeout_seconds,
    )
    return {
        "status": final_res["status"],
        "source": label,
        "repaired": False,
        "attempts_count": len(attempts),
        "max_retries": retries_limit,
        "final_source": current_source,
        "final_result": final_res,
        "attempts": attempts,
    }


def verify_lean_file(
    path: Path,
    *,
    lean_bin: str | None = None,
    require_lean: bool = False,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    """Verify a `.lean` file on disk."""
    if not path.exists():
        return {
            "status": "failed",
            "source": str(path),
            "kernel_checked": False,
            "forbidden_tokens": [],
            "reason": f"Lean file not found: {path}",
        }
    return verify_lean_source(
        path.read_text(encoding="utf-8"),
        label=str(path),
        lean_bin=lean_bin,
        require_lean=require_lean,
        timeout_seconds=timeout_seconds,
    )


def verify_markdown_lean_blocks(
    text: str,
    *,
    label: str = "model_output",
    lean_bin: str | None = None,
    require_lean: bool = False,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    """Extract and verify all fenced Lean 4 code blocks from model output text."""
    blocks = extract_lean_blocks(text)
    if not blocks:
        return {
            "status": "skipped",
            "source": label,
            "blocks_found": 0,
            "results": [],
            "reason": "No fenced ```lean4 / ```lean blocks found in text",
        }

    results = [
        verify_lean_source(
            block,
            label=f"{label}#block-{idx}",
            lean_bin=lean_bin,
            require_lean=require_lean,
            timeout_seconds=timeout_seconds,
        )
        for idx, block in enumerate(blocks, start=1)
    ]
    if any(r["status"] == "failed" for r in results):
        status = "failed"
    elif any(r["status"] == "passed" for r in results):
        status = "passed"
    else:
        status = "skipped"
    return {
        "status": status,
        "source": label,
        "blocks_found": len(blocks),
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify Lean 4 files or fenced ```lean4 blocks from LLM output."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--file", type=Path, help="Path to a .lean file to verify.")
    group.add_argument(
        "--from-text",
        type=Path,
        help="Path to a markdown/text file containing fenced ```lean4 blocks.",
    )
    parser.add_argument(
        "--lean-bin",
        type=str,
        default=None,
        help="Optional explicit path to the `lean` executable.",
    )
    parser.add_argument(
        "--require-lean",
        action="store_true",
        help="Fail instead of skipping when `lean` is not installed.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="Compiler timeout in seconds.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="Optional JSON report output path.",
    )
    parser.add_argument(
        "--repair-retries",
        type=int,
        default=0,
        help="Closed-loop proof repair retries (1-3 recommended) feeding errors back to the LLM.",
    )
    parser.add_argument(
        "--provider",
        type=str,
        default=None,
        help="Provider for --repair-retries (mlx, ollama, or openai_compat).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Model ID for --repair-retries.",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=None,
        help="Base URL for ollama/openai_compat during --repair-retries.",
    )
    parser.add_argument(
        "--api-key-env",
        type=str,
        default=None,
        help="Env var holding the API key for openai_compat during --repair-retries.",
    )
    parser.add_argument(
        "--sandbox-dir",
        type=Path,
        default=Path(".sandbox-prover-v2"),
        help="Isolated sandbox directory for MLX cache during --repair-retries.",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=512,
        help="Max tokens generated per repair attempt.",
    )
    args = parser.parse_args()

    def _build_repair_generator():
        script_dir = str(Path(__file__).resolve().parent)
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        from check_llm_fit import resolve_target, run_provider_inference

        resolved = resolve_target(
            None,
            provider=args.provider,
            model=args.model,
            base_url=args.base_url,
            api_key_env=args.api_key_env,
        )
        loaded_mlx = None
        if resolved["provider"] == "mlx":
            hf_cache = args.sandbox_dir.resolve() / ".hf_cache"
            hf_cache.mkdir(parents=True, exist_ok=True)
            os.environ["HF_HOME"] = str(hf_cache)
            os.environ["HF_HUB_CACHE"] = str(hf_cache / "hub")
            os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
            from mlx_lm import load

            loaded_mlx = load(resolved["model"])

        def _gen(prompt: str) -> dict[str, Any]:
            return run_provider_inference(
                provider=resolved["provider"],
                model_id=resolved["model"],
                prompt=prompt,
                max_tokens=args.max_tokens,
                sandbox_dir=args.sandbox_dir,
                base_url=resolved["base_url"],
                api_key_env=resolved["api_key_env"],
                loaded_mlx=loaded_mlx,
            )

        return _gen

    if args.file:
        if args.repair_retries > 0 and args.file.exists():
            gen_fn = _build_repair_generator()
            result = repair_lean_proof(
                args.file.read_text(encoding="utf-8"),
                gen_fn,
                label=str(args.file),
                lean_bin=args.lean_bin,
                require_lean=args.require_lean,
                timeout_seconds=args.timeout,
                max_retries=args.repair_retries,
            )
        else:
            result = verify_lean_file(
                args.file,
                lean_bin=args.lean_bin,
                require_lean=args.require_lean,
                timeout_seconds=args.timeout,
            )
    else:
        text = args.from_text.read_text(encoding="utf-8")
        if args.repair_retries > 0:
            blocks = extract_lean_blocks(text)
            if not blocks:
                result = {
                    "status": "skipped",
                    "source": str(args.from_text),
                    "blocks_found": 0,
                    "results": [],
                    "reason": "No fenced ```lean4 / ```lean blocks found in text",
                }
            else:
                gen_fn = _build_repair_generator()
                repairs = [
                    repair_lean_proof(
                        block,
                        gen_fn,
                        label=f"{args.from_text}#block-{idx}",
                        lean_bin=args.lean_bin,
                        require_lean=args.require_lean,
                        timeout_seconds=args.timeout,
                        max_retries=args.repair_retries,
                    )
                    for idx, block in enumerate(blocks, start=1)
                ]
                if any(r["status"] == "failed" for r in repairs):
                    status = "failed"
                elif any(r["status"] == "passed" for r in repairs):
                    status = "passed"
                else:
                    status = "skipped"
                result = {
                    "status": status,
                    "source": str(args.from_text),
                    "blocks_found": len(blocks),
                    "results": repairs,
                }
        else:
            result = verify_markdown_lean_blocks(
                text,
                label=str(args.from_text),
                lean_bin=args.lean_bin,
                require_lean=args.require_lean,
                timeout_seconds=args.timeout,
            )

    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(result, indent=2))
    return 1 if result["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
