#!/usr/bin/env python3
"""Generic-target and PR-diff verification runner for proofgate.

Accepts any source file(s), unified diff, or git diff (Python, JavaScript,
TypeScript, Go, Rust, etc.) and runs a 3-stage verification pipeline:
  1. Context extraction & prompt generation tailored to the target language
     (edge-case invariants + property-based fuzz tests + Lean 4 specification).
  2. Optional open-source prover LLM call via `scripts/check_llm_fit.py`
     (`mlx` default, `ollama`, or `openai_compat`).
  3. Formal & property-based verification:
       - Runs `scripts/verify_lean.py` on any companion `--spec` file and any
         fenced ```` ```lean4 ```` / ```` ```lean ```` blocks returned by the LLM.
       - Supports closed-loop proof repair (`--repair-retries 1..3`) feeding
         forbidden-token / `lean` compiler errors back into the prover LLM.
       - Optionally executes property-based fuzz tests (`--fuzz-file` with
         `--run-fuzz`, using `hypothesis`+`pytest` for Python, `node --test` for
         JS/TS, or `go test` for Go). LLM-generated fuzz code is only executed
         when `--execute-generated-fuzz` is explicitly passed.

Stdlib-only. Exits 0 on pass/skip (unless `--require-lean` or `--strict`), 1 on fail.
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

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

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

DIFF_FILE_RE = re.compile(r"^\+\+\+\s+b/(.+)$", re.MULTILINE)
PYTHON_FENCE_RE = re.compile(r"```(?:python|py)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)

EXT_TO_LANG: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".lean": "lean",
}

FUZZ_GUIDANCE: dict[str, str] = {
    "python": (
        "a runnable `hypothesis` property-based test module (`from hypothesis import given, strategies as st`) "
        "in a fenced ```python block testing boundary cases and formal invariants"
    ),
    "javascript": (
        "a property-based test using `node:test` and `fast-check` (or randomized invariant checks) "
        "in a fenced ```javascript block"
    ),
    "typescript": (
        "a property-based test using `node:test` and `fast-check` (or randomized invariant checks) "
        "in a fenced ```typescript block"
    ),
    "go": (
        "a Go fuzz or `testing/quick` property test (`func Fuzz...` or `quick.Check`) "
        "in a fenced ```go block"
    ),
}


def find_sandbox_lean(sandbox_dir: Path) -> str | None:
    """Auto-detect an isolated Lean 4 binary inside `.sandbox-prover-v2/.lean4/`."""
    lean_root = sandbox_dir.resolve() / ".lean4"
    if not lean_root.exists():
        return None
    matches = sorted(lean_root.glob("lean-*/bin/lean"))
    return str(matches[-1]) if matches else None


def detect_language_from_path(path_str: str) -> str:
    """Infer programming language from a file extension."""
    return EXT_TO_LANG.get(Path(path_str).suffix.lower(), "unknown")


def detect_languages(files: list[str], diff_text: str = "") -> list[str]:
    """Infer unique languages from explicit target file paths and/or diff headers."""
    candidates = list(files)
    if diff_text:
        for match in DIFF_FILE_RE.findall(diff_text):
            if match != "/dev/null":
                candidates.append(match.strip())
    seen: list[str] = []
    for path_str in candidates:
        lang = detect_language_from_path(path_str)
        if lang != "unknown" and lang not in seen:
            seen.append(lang)
    return seen or ["unknown"]


def extract_diff_files(diff_text: str) -> list[str]:
    """Extract modified/added file paths from unified diff headers."""
    files: list[str] = []
    for match in DIFF_FILE_RE.findall(diff_text):
        cleaned = match.strip()
        if cleaned != "/dev/null" and cleaned not in files:
            files.append(cleaned)
    return files


def read_git_diff(ref: str) -> str:
    """Run `git diff` for a ref expression (or `staged` for `--cached`)."""
    if ref == "staged":
        cmd = ["git", "diff", "--cached"]
    else:
        cmd = ["git", "diff", ref]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"`{' '.join(cmd)}` failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def extract_python_blocks(text: str) -> list[str]:
    """Extract fenced ```python code blocks from markdown/text."""
    return [block.strip() for block in PYTHON_FENCE_RE.findall(text) if block.strip()]


def build_generic_prompt(
    *,
    target_label: str,
    content: str,
    languages: list[str],
    is_diff: bool,
    max_content_chars: int = 12000,
) -> str:
    """Build a structured verification prompt for any source file or PR diff."""
    primary_lang = languages[0] if languages else "unknown"
    kind_label = "unified PR diff" if is_diff else f"{primary_lang} source file(s)"
    fence_lang = "diff" if is_diff else (primary_lang if primary_lang != "unknown" else "text")
    fuzz_hint = FUZZ_GUIDANCE.get(
        primary_lang,
        "a concise property-based or randomized edge-case test suite in a fenced code block",
    )
    trimmed = content.strip()
    if len(trimmed) > max_content_chars:
        trimmed = trimmed[:max_content_chars] + "\n... [truncated]"

    return (
        "You are a formal verification and testing engineer in an enterprise CI/CD gate called proofgate.\n"
        f"Target: {target_label} ({kind_label})\n"
        f"Detected language(s): {', '.join(languages)}\n\n"
        f"```{fence_lang}\n"
        f"{trimmed}\n"
        "```\n\n"
        "Respond concisely with:\n"
        "1. **RISK & INVARIANTS:** List the critical edge cases and invariants that must hold "
        "(empty inputs, boundary values, malformed inputs, overflow/encoding, error paths).\n"
        f"2. **PROPERTY-BASED FUZZ TESTS:** Provide {fuzz_hint}.\n"
        "3. **LEAN 4 SPECIFICATION:** Provide a single self-contained pure Lean 4 specification "
        "and proof inside a ```lean4 block (no Mathlib imports, and ZERO `sorry`, `admit`, "
        "`native_decide`, `axiom`, `unsafe`, `implemented_by`, or `@[extern]`).\n"
    )


def run_fuzz_file(
    fuzz_path: Path,
    *,
    target_path: Path | None = None,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    """Execute a trusted, user-supplied property-based fuzz test file.

    Supports Python (`pytest`, noting `hypothesis` availability), JavaScript/TS
    (`node --test`), and Go (`go test`). Gracefully skips if the runtime is absent.
    """
    if not fuzz_path.exists():
        return {
            "status": "failed",
            "file": str(fuzz_path),
            "reason": f"Fuzz test file not found: {fuzz_path}",
        }

    lang = detect_language_from_path(str(fuzz_path))
    env = os.environ.copy()
    if target_path and target_path.exists():
        target_dir = str(target_path.resolve().parent)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{target_dir}{os.pathsep}{existing_pp}" if existing_pp else target_dir

    if lang == "python":
        source = fuzz_path.read_text(encoding="utf-8")
        uses_hypothesis = "hypothesis" in source
        if uses_hypothesis:
            check_hyp = subprocess.run(
                [sys.executable, "-c", "import hypothesis"],
                capture_output=True,
                text=True,
            )
            if check_hyp.returncode != 0:
                return {
                    "status": "skipped",
                    "runner": "pytest+hypothesis",
                    "file": str(fuzz_path),
                    "reason": (
                        "hypothesis is not installed in the active Python environment "
                        "(install via `pip install hypothesis pytest` or `setup_sandbox.sh --with-hypothesis`)."
                    ),
                }
        check_pytest = subprocess.run(
            [sys.executable, "-c", "import pytest"],
            capture_output=True,
            text=True,
        )
        if check_pytest.returncode != 0:
            return {
                "status": "skipped",
                "runner": "pytest",
                "file": str(fuzz_path),
                "reason": "pytest is not installed in the active Python environment.",
            }
        cmd = [sys.executable, "-m", "pytest", str(fuzz_path), "-q"]
        runner = "pytest+hypothesis" if uses_hypothesis else "pytest"
    elif lang in ("javascript", "typescript"):
        node = shutil.which("node")
        if not node:
            return {
                "status": "skipped",
                "runner": "node --test",
                "file": str(fuzz_path),
                "reason": "node binary not found on PATH.",
            }
        cmd = [node, "--test", str(fuzz_path)]
        runner = "node --test"
    elif lang == "go":
        go_bin = shutil.which("go")
        if not go_bin:
            return {
                "status": "skipped",
                "runner": "go test",
                "file": str(fuzz_path),
                "reason": "go binary not found on PATH.",
            }
        cmd = [go_bin, "test", "-v", str(fuzz_path)]
        runner = "go test"
    else:
        return {
            "status": "skipped",
            "runner": "none",
            "file": str(fuzz_path),
            "reason": f"No built-in fuzz runner for language {lang!r}.",
        }

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "failed",
            "runner": runner,
            "file": str(fuzz_path),
            "reason": f"{runner} timed out after {timeout_seconds}s",
        }
    elapsed = round(time.perf_counter() - t0, 2)
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return {
        "status": "passed" if proc.returncode == 0 else "failed",
        "runner": runner,
        "file": str(fuzz_path),
        "exit_code": proc.returncode,
        "elapsed_seconds": elapsed,
        "output": output[:2000],
    }


def run_generated_python_fuzz(
    model_output: str,
    *,
    target_path: Path | None = None,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    """Execute LLM-generated Hypothesis Python blocks when explicitly opted in."""
    blocks = extract_python_blocks(model_output)
    hyp_blocks = [b for b in blocks if "hypothesis" in b or "@given" in b]
    if not hyp_blocks:
        return {
            "status": "skipped",
            "runner": "pytest+hypothesis",
            "reason": "No fenced ```python block using hypothesis found in LLM output.",
        }
    with tempfile.TemporaryDirectory(prefix="proofgate-fuzz-") as tmp:
        fuzz_file = Path(tmp) / "test_generated_properties.py"
        fuzz_file.write_text(hyp_blocks[0] + "\n", encoding="utf-8")
        return run_fuzz_file(fuzz_file, target_path=target_path, timeout_seconds=timeout_seconds)


def compute_overall_status(
    *,
    model_analysis: dict[str, Any] | None,
    lean_spec: dict[str, Any] | None,
    lean_model_blocks: dict[str, Any] | None,
    fuzz_result: dict[str, Any] | None,
    strict: bool = False,
) -> str:
    """Compute final gate status from all executed verification stages."""
    checks = [model_analysis, lean_spec, lean_model_blocks, fuzz_result]
    if any(c and c.get("status") == "failed" for c in checks):
        return "failed"
    if strict and any(c and c.get("status") == "skipped" for c in checks if c is not None):
        return "failed"
    return "passed"


def format_target_markdown(report: dict[str, Any]) -> str:
    """Format a concise Markdown summary suitable for reports and $GITHUB_STEP_SUMMARY."""
    status_label = report["overall_status"].upper()
    lines = [
        f"## proofgate Target Gate: **{status_label}**",
        "",
        f"- **Target:** `{report['target_label']}`",
        f"- **Languages:** `{', '.join(report['languages'])}`",
        f"- **Provider:** `{report['provider']}` | **Model:** `{report['model']}`",
        f"- **Repair retries:** `{report['repair_retries']}`",
    ]
    if report.get("diff_files"):
        lines.append(f"- **Files in diff:** {', '.join(f'`{f}`' for f in report['diff_files'])}")

    ls = report.get("lean_spec")
    if ls:
        extra = ""
        if ls.get("attempts_count"):
            extra = f" (attempts={ls['attempts_count']}, repaired={ls.get('repaired', False)})"
        lines.append(f"- **Companion Lean 4 spec:** `{ls['status'].upper()}`{extra}")

    lm = report.get("lean_model_blocks")
    if lm:
        lines.append(
            f"- **LLM Lean 4 blocks ({lm.get('blocks_found', 0)}):** `{lm['status'].upper()}`"
        )

    fz = report.get("fuzz_result")
    if fz:
        lines.append(
            f"- **Property-based fuzz ({fz.get('runner', 'fuzz')}):** `{fz['status'].upper()}`"
        )
        if fz.get("reason"):
            lines.append(f"  - {fz['reason']}")

    ma = report.get("model_analysis")
    if ma and ma.get("status") == "passed" and ma.get("output"):
        lines.extend(
            [
                "",
                f"### Prover LLM Output (`{ma.get('measured_tps', 0)} tok/s`)",
                "",
                "````text",
                ma["output"],
                "````",
            ]
        )
    elif ma and ma.get("reason"):
        lines.extend(["", "### Prover LLM", f"- {ma['reason']}"])

    return "\n".join(lines) + "\n"


def _make_llm_generator(
    *,
    resolved: dict[str, Any],
    max_tokens: int,
    sandbox_dir: Path,
    loaded_mlx: tuple[Any, Any] | None,
):
    def _gen(prompt: str) -> dict[str, Any]:
        return run_provider_inference(
            provider=resolved["provider"],
            model_id=resolved["model"],
            prompt=prompt,
            max_tokens=max_tokens,
            sandbox_dir=sandbox_dir,
            base_url=resolved["base_url"],
            api_key_env=resolved["api_key_env"],
            loaded_mlx=loaded_mlx,
        )

    return _gen


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify any source file or PR/git diff with proofgate (LLM + Lean 4 + fuzzing)."
    )
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument(
        "--file",
        type=Path,
        action="append",
        dest="files",
        help="Source file to verify (repeatable).",
    )
    input_group.add_argument(
        "--diff",
        type=str,
        help="Path to a unified diff file, or '-' to read from stdin.",
    )
    input_group.add_argument(
        "--git-diff",
        type=str,
        help="Git diff reference expression (e.g. 'HEAD~1', 'origin/main...HEAD', or 'staged').",
    )
    parser.add_argument(
        "--spec",
        type=Path,
        default=None,
        help="Optional companion Lean 4 specification file to verify.",
    )
    parser.add_argument(
        "--fuzz-file",
        type=Path,
        default=None,
        help="Optional trusted property-based fuzz test file (hypothesis/node:test/go test).",
    )
    parser.add_argument(
        "--run-fuzz",
        action="store_true",
        help="Execute --fuzz-file against the target.",
    )
    parser.add_argument(
        "--execute-generated-fuzz",
        action="store_true",
        help="OPT-IN: execute LLM-generated Python Hypothesis tests in a temporary directory.",
    )
    parser.add_argument(
        "--prompt-only",
        action="store_true",
        help="Skip LLM inference; emit the structured prompt and run any deterministic checks.",
    )
    parser.add_argument(
        "--repair-retries",
        type=int,
        default=0,
        help="Closed-loop Lean 4 proof repair retries (1-3 recommended when LLM is enabled).",
    )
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
        help="Model ID (default: PROOFGATE_MODEL or DeepSeek-Prover-V2-7B-4bit).",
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
        default=640,
        help="Max tokens generated per LLM call.",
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
        help="Fail if `lean` binary is not installed.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail if any enabled verification stage is skipped.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="Optional JSON report output path.",
    )
    parser.add_argument(
        "--markdown-report",
        type=Path,
        default=None,
        help="Optional Markdown summary output path.",
    )
    args = parser.parse_args()

    is_diff = False
    diff_files: list[str] = []
    primary_target_path: Path | None = None

    if args.files:
        parts = []
        file_names = [str(p) for p in args.files]
        primary_target_path = args.files[0]
        for p in args.files:
            if not p.exists():
                print(f"Error: Target file not found: {p}", file=sys.stderr)
                return 1
            parts.append(f"### File: {p}\n{p.read_text(encoding='utf-8')}")
        content = "\n\n".join(parts)
        target_label = ", ".join(file_names)
        languages = detect_languages(file_names)
    elif args.diff is not None:
        is_diff = True
        if args.diff == "-":
            content = sys.stdin.read()
            target_label = "stdin.diff"
        else:
            diff_path = Path(args.diff)
            if not diff_path.exists():
                print(f"Error: Diff file not found: {diff_path}", file=sys.stderr)
                return 1
            content = diff_path.read_text(encoding="utf-8")
            target_label = str(diff_path)
        diff_files = extract_diff_files(content)
        languages = detect_languages([], content)
    else:
        is_diff = True
        try:
            content = read_git_diff(args.git_diff)
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        target_label = f"git diff {args.git_diff}"
        diff_files = extract_diff_files(content)
        languages = detect_languages([], content)

    resolved = resolve_target(
        None,
        provider=args.provider,
        model=args.model,
        base_url=args.base_url,
        api_key_env=args.api_key_env,
    )
    lean_bin = args.lean_bin or find_sandbox_lean(args.sandbox_dir)
    prompt = build_generic_prompt(
        target_label=target_label,
        content=content,
        languages=languages,
        is_diff=is_diff,
    )

    loaded_mlx = None
    if not args.prompt_only and resolved["provider"] == "mlx":
        hf_cache = args.sandbox_dir.resolve() / ".hf_cache"
        hf_cache.mkdir(parents=True, exist_ok=True)
        os.environ["HF_HOME"] = str(hf_cache)
        os.environ["HF_HUB_CACHE"] = str(hf_cache / "hub")
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        from mlx_lm import load

        loaded_mlx = load(resolved["model"])

    gen_fn = None
    model_analysis = None
    if not args.prompt_only:
        gen_fn = _make_llm_generator(
            resolved=resolved,
            max_tokens=args.max_tokens,
            sandbox_dir=args.sandbox_dir,
            loaded_mlx=loaded_mlx,
        )
        model_analysis = gen_fn(prompt)

    lean_spec = None
    if args.spec:
        if args.repair_retries > 0 and gen_fn is not None and args.spec.exists():
            lean_spec = repair_lean_proof(
                args.spec.read_text(encoding="utf-8"),
                gen_fn,
                label=str(args.spec),
                lean_bin=lean_bin,
                require_lean=args.require_lean,
                max_retries=args.repair_retries,
            )
        else:
            lean_spec = verify_lean_file(
                args.spec,
                lean_bin=lean_bin,
                require_lean=args.require_lean,
            )

    lean_model_blocks = None
    if model_analysis and model_analysis.get("status") == "passed":
        output_text = model_analysis.get("output", "")
        if args.repair_retries > 0 and gen_fn is not None:
            blocks = extract_lean_blocks(output_text)
            if blocks:
                repaired = [
                    repair_lean_proof(
                        block,
                        gen_fn,
                        label=f"{target_label}:llm#block-{idx}",
                        lean_bin=lean_bin,
                        require_lean=args.require_lean,
                        max_retries=args.repair_retries,
                    )
                    for idx, block in enumerate(blocks, start=1)
                ]
                if any(r["status"] == "failed" for r in repaired):
                    b_status = "failed"
                elif any(r["status"] == "passed" for r in repaired):
                    b_status = "passed"
                else:
                    b_status = "skipped"
                lean_model_blocks = {
                    "status": b_status,
                    "source": f"{target_label}:llm",
                    "blocks_found": len(blocks),
                    "results": repaired,
                }
            else:
                lean_model_blocks = {
                    "status": "skipped",
                    "source": f"{target_label}:llm",
                    "blocks_found": 0,
                    "results": [],
                    "reason": "No fenced ```lean4 / ```lean blocks found in LLM output",
                }
        else:
            lean_model_blocks = verify_markdown_lean_blocks(
                output_text,
                label=f"{target_label}:llm",
                lean_bin=lean_bin,
                require_lean=args.require_lean,
            )

    fuzz_result = None
    if args.fuzz_file and args.run_fuzz:
        fuzz_result = run_fuzz_file(args.fuzz_file, target_path=primary_target_path)
    elif (
        args.execute_generated_fuzz
        and model_analysis
        and model_analysis.get("status") == "passed"
    ):
        fuzz_result = run_generated_python_fuzz(
            model_analysis.get("output", ""),
            target_path=primary_target_path,
        )

    overall_status = compute_overall_status(
        model_analysis=model_analysis,
        lean_spec=lean_spec,
        lean_model_blocks=lean_model_blocks,
        fuzz_result=fuzz_result,
        strict=args.strict,
    )

    report: dict[str, Any] = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "target_label": target_label,
        "is_diff": is_diff,
        "diff_files": diff_files,
        "languages": languages,
        "provider": resolved["provider"],
        "model": resolved["model"],
        "repair_retries": args.repair_retries,
        "overall_status": overall_status,
        "prompt": prompt,
        "model_analysis": model_analysis,
        "lean_spec": lean_spec,
        "lean_model_blocks": lean_model_blocks,
        "fuzz_result": fuzz_result,
    }

    md = format_target_markdown(report)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.markdown_report:
        args.markdown_report.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_report.write_text(md, encoding="utf-8")

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(md)

    print(json.dumps(report, indent=2))
    return 1 if overall_status == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
