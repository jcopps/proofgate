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
from typing import Any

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
        "lean_bin": resolved_lean,
        "exit_code": 0,
        "elapsed_seconds": elapsed,
        "compiler_output": combined[:2000],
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
    args = parser.parse_args()

    if args.file:
        result = verify_lean_file(
            args.file,
            lean_bin=args.lean_bin,
            require_lean=args.require_lean,
            timeout_seconds=args.timeout,
        )
    else:
        result = verify_markdown_lean_blocks(
            args.from_text.read_text(encoding="utf-8"),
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
