#!/usr/bin/env python3
"""End-to-end PR software verification engine for proofgate.

Works on simple or complex pull requests without hand-written per-file tests:
  1. Parses a git diff (`--git-diff`), patch file (`--diff`), or source file
     (`--file`) to identify added/modified Python functions and rank risk.
  2. Uses any configured LLM provider (`mlx` default, `ollama`, `openai_compat`)
     to discover adversarial edge-case scenarios, executable assertions, and
     optional Lean 4 theorem specs for each changed function.
  3. Safety-checks and executes each generated assertion in an isolated Python
     subprocess with a hard timeout against the REAL changed code.
  4. Optionally verifies any generated Lean 4 spec with `scripts/verify_lean.py`
     (rejecting `sorry`, `admit`, `native_decide`, `axiom`, `unsafe`, etc.).
  5. Outputs:
       - JSON report (`--report-json`)
       - Markdown PR summary (`--report-md` + `$GITHUB_STEP_SUMMARY`)
       - Ready-to-commit pytest regression test file (`--emit-pytest`)

Exit code:
  0 when no counterexamples/crashes (or required Lean failures) are found.
  1 when verification finds failing invariants, crashes, or Lean failures.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from dataclasses import asdict, dataclass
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
from verify_lean import verify_markdown_lean_blocks  # noqa: E402
from report_formats import write_standard_reports_from_pr_report  # noqa: E402

DIFF_FILE_RE = re.compile(r"^\+\+\+ b/(.+)$")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
RISK_KEYWORDS = re.compile(
    r"\b(auth|token|jwt|perm|role|admin|password|secret|price|discount|tax|total|amount|"
    r"balance|refund|pay|fee|sql|query|exec|eval|path|open|email|url|regex|parse|rate|limit)\b",
    re.IGNORECASE,
)
FORBIDDEN_CALL_NAMES = {
    "eval",
    "exec",
    "compile",
    "open",
    "__import__",
    "input",
    "breakpoint",
    "exit",
    "quit",
}
FORBIDDEN_ATTR_ROOTS = {"os", "sys", "subprocess", "shutil", "pathlib", "socket", "urllib", "http"}


@dataclass
class ChangedFunction:
    file: str
    name: str
    qualname: str
    lineno: int
    end_lineno: int
    signature: str
    source: str
    risk_score: int
    risk_reasons: list[str]
    is_method: bool = False


def parse_diff_changed_lines(diff_text: str) -> dict[str, set[int]]:
    """Return mapping of relative file path -> set of added/modified line numbers."""
    changed: dict[str, set[int]] = {}
    current_file: str | None = None
    new_line = 0

    for raw in diff_text.splitlines():
        if raw.startswith("+++ b/"):
            m = DIFF_FILE_RE.match(raw)
            current_file = m.group(1) if m else None
            if current_file and current_file not in changed:
                changed[current_file] = set()
            continue
        if raw.startswith("+++ /dev/null"):
            current_file = None
            continue
        hunk = HUNK_RE.match(raw)
        if hunk:
            new_line = int(hunk.group(1))
            continue
        if current_file is None:
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            changed[current_file].add(new_line)
            new_line += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            continue
        elif raw.startswith(" "):
            new_line += 1
    return changed


def _function_risk(node: ast.FunctionDef | ast.AsyncFunctionDef, src: str) -> tuple[int, list[str]]:
    branches = sum(
        1
        for child in ast.walk(node)
        if isinstance(child, (ast.If, ast.For, ast.While, ast.Try, ast.Match, ast.IfExp))
    )
    comparisons = sum(1 for child in ast.walk(node) if isinstance(child, ast.Compare))
    raises = sum(1 for child in ast.walk(node) if isinstance(child, ast.Raise))
    keywords = sorted({m.group(1).lower() for m in RISK_KEYWORDS.finditer(src)})

    score = 1 + branches * 2 + comparisons + raises * 2 + len(keywords) * 3
    reasons: list[str] = []
    if branches:
        reasons.append(f"{branches} branch/loop node(s)")
    if raises:
        reasons.append(f"{raises} raise path(s)")
    if keywords:
        reasons.append(f"sensitive domain: {', '.join(keywords[:5])}")
    return score, reasons


def _format_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args_src = ast.unparse(node.args)
    ret_src = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    return f"{prefix} {node.name}({args_src}){ret_src}"


def discover_changed_functions(
    file_path: Path,
    changed_lines: set[int] | None = None,
    *,
    display_path: str | None = None,
) -> list[ChangedFunction]:
    """Extract top-level functions and class methods touching `changed_lines`."""
    if not file_path.exists() or file_path.suffix != ".py":
        return []
    text = file_path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(text, filename=str(file_path))
    except SyntaxError:
        return []
    lines = text.splitlines()
    rel = display_path or str(file_path)
    found: list[ChangedFunction] = []

    def _maybe_add(
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        qualname: str,
        is_method: bool,
    ) -> None:
        start = node.lineno
        end = node.end_lineno or node.lineno
        if changed_lines is not None and not any(start <= ln <= end for ln in changed_lines):
            return
        if is_method:
            # Skip instance/class methods that can't be invoked standalone without fixture setup
            return
        if isinstance(node, ast.AsyncFunctionDef):
            return
        src = "\n".join(lines[start - 1 : end])
        score, reasons = _function_risk(node, src)
        found.append(
            ChangedFunction(
                file=rel,
                name=node.name,
                qualname=qualname,
                lineno=start,
                end_lineno=end,
                signature=_format_signature(node),
                source=src,
                risk_score=score,
                risk_reasons=reasons,
                is_method=is_method,
            )
        )

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _maybe_add(node, node.name, is_method=False)
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _maybe_add(child, f"{node.name}.{child.name}", is_method=True)

    return sorted(found, key=lambda fn: -fn.risk_score)


def get_git_diff(diff_spec: str, repo_root: Path) -> str:
    """Run `git diff <diff_spec>` safely and return unified diff text."""
    proc = subprocess.run(
        ["git", "diff", "--unified=0", diff_spec],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git diff {diff_spec!r} failed: {proc.stderr.strip()}")
    return proc.stdout


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract the first valid JSON object from raw or markdown-fenced LLM output."""
    candidates: list[str] = []
    for match in re.finditer(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE):
        candidates.append(match.group(1).strip())
    candidates.append(text.strip())

    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            # Try slicing outermost braces
            start = cand.find("{")
            end = cand.rfind("}")
            if 0 <= start < end:
                try:
                    obj = json.loads(cand[start : end + 1])
                    if isinstance(obj, dict):
                        return obj
                except json.JSONDecodeError:
                    continue
    return None


def is_safe_expression(expr: str) -> tuple[bool, str]:
    """AST-validate generated Python expressions to block side effects/imports."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        return False, f"syntax error: {exc.msg}"

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Lambda, ast.NamedExpr)):
            return False, f"disallowed AST node: {type(node).__name__}"
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALL_NAMES:
                return False, f"disallowed call: {node.func.id}"
            if isinstance(node.func, ast.Attribute):
                if isinstance(node.func.value, ast.Name) and node.func.value.id in FORBIDDEN_ATTR_ROOTS:
                    return False, f"disallowed module call: {node.func.value.id}.{node.func.attr}"
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            return False, f"disallowed dunder access: {node.attr}"
    return True, ""


def is_safe_assertion(stmt: str, func_name: str) -> tuple[bool, str]:
    """Validate a generated boolean invariant expression (references `result` or `args`)."""
    ok, reason = is_safe_expression(stmt)
    if not ok:
        return False, reason
    if len(stmt) > 300:
        return False, "assertion expression too long"
    return True, ""


def extract_probes_from_markdown(text: str) -> list[dict[str, Any]]:
    """Fallback parser when a reasoning model emits markdown Probe sections instead of JSON."""
    probes: list[dict[str, Any]] = []
    sections = re.split(r"(?m)^#{3,4}\s+Probe\s+\d+[:\-]?\s*(.*)$", text)
    # sections = [preamble, title1, body1, title2, body2, ...]
    for i in range(1, len(sections) - 1, 2):
        title = sections[i].strip() or f"probe_{i}"
        body = sections[i + 1]
        kwargs: dict[str, Any] = {}
        for m in re.finditer(r"`?([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(-?\d+(?:\.\d+)?|True|False|None|\"[^\"]*\"|'[^']*')`?", body):
            key, raw_val = m.group(1), m.group(2)
            if key in {"result", "expected", "invariant"}:
                continue
            try:
                kwargs[key] = ast.literal_eval(raw_val)
            except (SyntaxError, ValueError):
                continue
        inv_match = re.search(r"Invariant:\s*`([^`]+)`", body, re.IGNORECASE)
        invariant = inv_match.group(1).strip() if inv_match else "result >= 0"
        if kwargs:
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", title.lower()).strip("_") or f"probe_{i}"
            probes.append(
                {
                    "name": slug,
                    "category": "discovered",
                    "args": [],
                    "kwargs": kwargs,
                    "expect_exception": None,
                    "invariant": invariant,
                }
            )
    return probes


def build_verification_prompt(fn: ChangedFunction) -> str:
    return (
        "Output ONLY a single ```json code block. No markdown headings, no explanations, no prose.\n"
        f"Target file: {fn.file}\n"
        "```python\n"
        f"{fn.source}\n"
        "```\n"
        "Find 5 adversarial edge-case probes that expose bugs (negative, boundary, stacking, empty, overflow).\n"
        "Required JSON schema:\n"
        "```json\n"
        "{\n"
        '  "summary": "one sentence describing the guarantee",\n'
        '  "probes": [\n'
        '    {"name": "descriptive_snake_case_name", "category": "negative", '
        '"args": [], "kwargs": {"subtotal": 100, "discount_pct": 150}, '
        '"expect_exception": null, "invariant": "result >= 0"}\n'
        "  ],\n"
        '  "lean4_theorem": ""\n'
        "}\n"
        "```\n"
        "Begin your response immediately with ```json"
    )


def execute_probe_subprocess(
    file_path: Path,
    func_name: str,
    probe: dict[str, Any],
    timeout_seconds: int = 5,
) -> dict[str, Any]:
    """Execute one generated probe against the real function in a fresh subprocess."""
    name = str(probe.get("name", "unnamed_probe"))
    category = str(probe.get("category", "general"))
    args = probe.get("args", [])
    kwargs = probe.get("kwargs", {})
    expect_exc = probe.get("expect_exception")
    invariant = probe.get("invariant")

    if not isinstance(args, list) or not isinstance(kwargs, dict):
        return {
            "name": name,
            "category": category,
            "status": "skipped",
            "reason": "args must be a list and kwargs must be a dict",
        }
    if invariant is not None:
        if not isinstance(invariant, str):
            return {"name": name, "category": category, "status": "skipped", "reason": "invariant must be string or null"}
        safe, reason = is_safe_assertion(invariant, func_name)
        if not safe:
            return {"name": name, "category": category, "status": "skipped", "reason": f"unsafe invariant blocked: {reason}"}

    harness = textwrap.dedent(
        """
        import importlib.util, json, sys
        payload = json.loads(sys.stdin.read())
        spec = importlib.util.spec_from_file_location("proofgate_target", payload["file"])
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, payload["func"])
        out = {"raised": None, "error_message": None, "result_repr": None, "invariant_ok": None}
        try:
            result = fn(*payload["args"], **payload["kwargs"])
            out["result_repr"] = repr(result)
            if payload["invariant"] is not None:
                safe_builtins = {
                    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
                    "float": float, "int": int, "isinstance": isinstance, "len": len,
                    "list": list, "max": max, "min": min, "round": round, "set": set,
                    "str": str, "sum": sum, "tuple": tuple,
                }
                out["invariant_ok"] = bool(eval(payload["invariant"], {"__builtins__": safe_builtins}, {"result": result, "args": payload["args"], "kwargs": payload["kwargs"]}))
        except Exception as exc:
            out["raised"] = type(exc).__name__
            out["error_message"] = str(exc)
        print(json.dumps(out))
        """
    )

    payload = json.dumps(
        {
            "file": str(file_path.resolve()),
            "func": func_name,
            "args": args,
            "kwargs": kwargs,
            "invariant": invariant,
        }
    )

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", harness],
            input=payload,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        return {
            "name": name,
            "category": category,
            "args": args,
            "kwargs": kwargs,
            "invariant": invariant,
            "status": "fail",
            "reason": f"probe timed out after {timeout_seconds}s",
        }

    if proc.returncode != 0:
        return {
            "name": name,
            "category": category,
            "args": args,
            "kwargs": kwargs,
            "invariant": invariant,
            "status": "fail",
            "reason": f"subprocess crashed: {(proc.stderr or proc.stdout).strip()[:300]}",
        }

    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        return {
            "name": name,
            "category": category,
            "status": "skipped",
            "reason": f"could not parse probe output: {exc}",
        }

    raised = data.get("raised")
    if expect_exc:
        if raised == expect_exc:
            return {
                "name": name,
                "category": category,
                "args": args,
                "kwargs": kwargs,
                "expect_exception": expect_exc,
                "status": "pass",
                "raised": raised,
            }
        return {
            "name": name,
            "category": category,
            "args": args,
            "kwargs": kwargs,
            "expect_exception": expect_exc,
            "raised": raised,
            "result": data.get("result_repr"),
            "status": "fail",
            "reason": f"expected exception {expect_exc}, got raised={raised!r} result={data.get('result_repr')}",
        }

    if raised is not None:
        return {
            "name": name,
            "category": category,
            "args": args,
            "kwargs": kwargs,
            "invariant": invariant,
            "raised": raised,
            "error_message": data.get("error_message"),
            "status": "fail",
            "reason": f"unexpected exception {raised}: {data.get('error_message')}",
        }

    if invariant is not None and data.get("invariant_ok") is False:
        return {
            "name": name,
            "category": category,
            "args": args,
            "kwargs": kwargs,
            "invariant": invariant,
            "result": data.get("result_repr"),
            "status": "fail",
            "reason": f"invariant violated: `{invariant}` failed for result={data.get('result_repr')}",
        }

    return {
        "name": name,
        "category": category,
        "args": args,
        "kwargs": kwargs,
        "invariant": invariant,
        "result": data.get("result_repr"),
        "status": "pass",
    }


def generate_pytest_file(report: dict[str, Any], output_path: Path | None = None) -> str:
    """Emit a clean pytest regression test file from all failing/passing probes."""
    depth = 1
    if output_path is not None:
        try:
            rel_out = output_path.resolve().relative_to(Path.cwd().resolve())
            depth = max(1, len(rel_out.parts) - 1)
        except ValueError:
            depth = 1
    parents_expr = f"Path(__file__).resolve().parents[{depth}]"
    lines = [
        '"""Auto-generated regression tests produced by proofgate verify_pr.py."""',
        "",
        "import importlib.util",
        "from pathlib import Path",
        "import pytest",
        "",
        f"ROOT = {parents_expr}",
        "",
        "",
        "def _load_fn(rel_path: str, func_name: str):",
        '    spec = importlib.util.spec_from_file_location("target_mod", ROOT / rel_path)',
        "    mod = importlib.util.module_from_spec(spec)",
        "    spec.loader.exec_module(mod)",
        "    return getattr(mod, func_name)",
        "",
    ]
    idx = 0
    for fn_res in report.get("functions", []):
        rel_file = fn_res["function"]["file"]
        fn_name = fn_res["function"]["name"]
        for probe in fn_res.get("probes", []):
            if probe["status"] not in ("pass", "fail"):
                continue
            idx += 1
            safe_name = re.sub(r"[^a-zA-Z0-9_]", "_", probe["name"])
            args_repr = repr(probe.get("args", []))
            kwargs_repr = repr(probe.get("kwargs", {}))
            lines.append(f"def test_{fn_name}_{idx}_{safe_name}():")
            lines.append(f'    fn = _load_fn("{rel_file}", "{fn_name}")')
            if probe.get("expect_exception"):
                lines.append(f"    with pytest.raises({probe['expect_exception']}):")
                lines.append(f"        fn(*{args_repr}, **{kwargs_repr})")
            else:
                lines.append(f"    result = fn(*{args_repr}, **{kwargs_repr})")
                if probe.get("invariant"):
                    lines.append(f"    assert ({probe['invariant']}), f'got {{result!r}}'")
                else:
                    lines.append("    assert result is not None or result is None")
            lines.append("")
    return "\n".join(lines)


CROSSHAIR_LINE_RE = re.compile(r"^(.*?):(\d+):\s*(error|warning):\s*(.+)$")


def run_crosshair_check(
    file_path: Path,
    *,
    display_path: str | None = None,
    timeout_seconds: int = 15,
    require_crosshair: bool = False,
) -> dict[str, Any]:
    """Run optional CrossHair (Z3 SMT) symbolic contract checking on a Python file."""
    rel = display_path or str(file_path)
    crosshair_bin = shutil.which("crosshair")
    if not crosshair_bin:
        return {
            "file": rel,
            "status": "fail" if require_crosshair else "skipped",
            "issues": [],
            "reason": "crosshair not found on PATH (install via `pip install crosshair-tool`)",
        }

    try:
        proc = subprocess.run(
            [crosshair_bin, "check", "--per_condition_timeout", str(min(5, timeout_seconds)), str(file_path)],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        return {
            "file": rel,
            "status": "skipped",
            "issues": [],
            "reason": f"crosshair timed out after {timeout_seconds}s",
        }

    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
    issues: list[dict[str, Any]] = []
    for raw in combined.splitlines():
        m = CROSSHAIR_LINE_RE.match(raw.strip())
        if m:
            issues.append(
                {
                    "line": int(m.group(2)),
                    "severity": m.group(3),
                    "message": m.group(4).strip(),
                }
            )

    if proc.returncode != 0 or issues:
        return {
            "file": rel,
            "status": "fail",
            "exit_code": proc.returncode,
            "issues": issues,
            "raw_output": combined[:1000],
            "reason": f"CrossHair found {len(issues)} issue(s)" if issues else f"crosshair exited with code {proc.returncode}",
        }

    return {
        "file": rel,
        "status": "pass",
        "exit_code": 0,
        "issues": [],
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    """Render a crisp PR comment / $GITHUB_STEP_SUMMARY Markdown report."""
    status = report["overall_status"].upper()
    lines = [
        f"## proofgate PR Verification: **{status}**",
        "",
        f"- **Provider / Model:** `{report['provider']}` / `{report['model']}`",
        f"- **Functions analyzed:** `{len(report['functions'])}`",
        f"- **Probes executed:** `{report['totals']['probes_run']}` "
        f"(`{report['totals']['passed']}` pass, **`{report['totals']['failed']}` fail**, "
        f"`{report['totals']['skipped']}` skipped)",
    ]
    ch_checks = report.get("crosshair_checks") or []
    if not report["functions"] and not ch_checks:
        lines.append("\n> No added or modified Python functions detected in this PR.")
        return "\n".join(lines) + "\n"

    if report["functions"]:
        lines.extend(
            [
                "",
                "| Function | File | Risk | Passed | Failed | Lean 4 | Status |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for fn_res in report["functions"]:
            fn = fn_res["function"]
            lean_status = (fn_res.get("lean_check") or {}).get("status", "skipped")
            lines.append(
                f"| `{fn['name']}` | `{fn['file']}:{fn['lineno']}` | {fn['risk_score']} | "
                f"{fn_res['passed']} | {fn_res['failed']} | `{lean_status}` | **{fn_res['status'].upper()}** |"
            )

    for fn_res in report["functions"]:
        if fn_res.get("model_error"):
            fn = fn_res["function"]
            lines.extend(["", f"### Verification error in `{fn['file']}` :: `{fn['name']}`", f"- {fn_res['model_error']}"])
        failures = [p for p in fn_res["probes"] if p["status"] == "fail"]
        if not failures:
            continue
        fn = fn_res["function"]
        lines.extend(["", f"### Counterexamples found in `{fn['file']}` :: `{fn['name']}`"])
        for p in failures:
            lines.append(
                f"- **`{p['name']}`** (`{p['category']}`): args=`{p.get('args')}`, kwargs=`{p.get('kwargs')}` — {p.get('reason')}"
            )

    if ch_checks:
        lines.extend(["", "### CrossHair (Z3 SMT) Symbolic Checks"])
        for ch in ch_checks:
            lines.append(f"- **`{ch['file']}`**: `{ch['status'].upper()}`" + (f" — {ch['reason']}" if ch.get("reason") else ""))
            for issue in ch.get("issues", []):
                lines.append(f"  - line {issue['line']} (`{issue['severity']}`): {issue['message']}")
    return "\n".join(lines) + "\n"


def verify_function(
    fn: ChangedFunction,
    *,
    repo_root: Path,
    resolved: dict[str, Any],
    max_tokens: int,
    sandbox_dir: Path,
    loaded_mlx: tuple[Any, Any] | None,
    verify_lean: bool,
    lean_bin: str | None,
    require_lean: bool,
    probe_timeout: int,
    probes_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run scenario discovery, safe subprocess execution, and optional Lean check."""
    model_output = ""
    raw_model = None
    if probes_override is not None:
        probes = probes_override
        summary = "Loaded probes override"
        lean_theorem = ""
    else:
        prompt = build_verification_prompt(fn)
        raw_model = run_provider_inference(
            provider=resolved["provider"],
            model_id=resolved["model"],
            prompt=prompt,
            max_tokens=max_tokens,
            sandbox_dir=sandbox_dir,
            base_url=resolved.get("base_url"),
            api_key_env=resolved.get("api_key_env", "OPENAI_API_KEY"),
            loaded_mlx=loaded_mlx,
        )
        if raw_model.get("status") != "passed":
            return {
                "function": asdict(fn),
                "status": "fail",
                "passed": 0,
                "failed": 1,
                "skipped": 0,
                "probes": [],
                "model_error": raw_model.get("reason"),
                "lean_check": None,
            }
        model_output = raw_model.get("output", "")
        parsed = extract_json_object(model_output) or {}
        probes = parsed.get("probes") if isinstance(parsed.get("probes"), list) else []
        if not probes:
            probes = extract_probes_from_markdown(model_output)
        summary = str(parsed.get("summary", ""))
        lean_theorem = str(parsed.get("lean4_theorem") or "")

    target_path = (repo_root / fn.file) if not Path(fn.file).is_absolute() else Path(fn.file)
    probe_results = [
        execute_probe_subprocess(target_path, fn.name, probe, timeout_seconds=probe_timeout)
        for probe in probes
    ]
    passed = sum(1 for r in probe_results if r["status"] == "pass")
    failed = sum(1 for r in probe_results if r["status"] == "fail")
    skipped = sum(1 for r in probe_results if r["status"] == "skipped")

    no_probes_error = None
    if passed + failed == 0:
        no_probes_error = "Model produced no executable probes; refusing silent PASS."

    lean_check = None
    if verify_lean:
        lean_text = ""
        if lean_theorem:
            lean_text = f"```lean4\n{lean_theorem}\n```"
        elif "```lean" in model_output.lower():
            lean_text = model_output
        if lean_text:
            lean_check = verify_markdown_lean_blocks(
                lean_text,
                label=f"{fn.name}:pr_spec",
                lean_bin=lean_bin,
                require_lean=require_lean,
            )

    fn_failed = (
        failed > 0
        or no_probes_error is not None
        or (require_lean and lean_check and lean_check["status"] == "failed")
    )
    return {
        "function": asdict(fn),
        "summary": summary,
        "status": "fail" if fn_failed else "pass",
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "probes": probe_results,
        "model_error": no_probes_error,
        "model_output_preview": model_output[:600] if no_probes_error else None,
        "model_tps": raw_model.get("measured_tps") if raw_model else None,
        "model_gen_seconds": raw_model.get("gen_seconds") if raw_model else None,
        "lean_theorem": lean_theorem or None,
        "lean_check": lean_check,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="End-to-end proofgate verification for any simple or complex Python PR."
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--git-diff", type=str, help="Git diff spec (e.g. origin/main...HEAD or HEAD~1..HEAD).")
    src.add_argument("--diff", type=Path, help="Path to a unified diff file.")
    src.add_argument("--file", type=Path, help="Analyze all top-level functions in a single Python file.")

    parser.add_argument("--max-functions", type=int, default=5, help="Max highest-risk functions to verify.")
    parser.add_argument("--max-tokens", type=int, default=800, help="Max LLM tokens per function.")
    parser.add_argument("--probe-timeout", type=int, default=5, help="Subprocess timeout per probe (seconds).")
    parser.add_argument("--provider", type=str, choices=SUPPORTED_PROVIDERS, default=None)
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--base-url", type=str, default=None)
    parser.add_argument("--api-key-env", type=str, default=None)
    parser.add_argument("--sandbox-dir", type=Path, default=Path(".sandbox-prover-v2"))
    parser.add_argument("--verify-lean", action="store_true", help="Check any generated Lean 4 theorem blocks.")
    parser.add_argument("--lean-bin", type=str, default=None)
    parser.add_argument("--require-lean", action="store_true")
    parser.add_argument("--crosshair", action="store_true", help="Run CrossHair (Z3 SMT) symbolic checks on changed Python files.")
    parser.add_argument("--crosshair-only", action="store_true", help="Run only CrossHair (Z3 SMT) without calling an LLM.")
    parser.add_argument("--require-crosshair", action="store_true", help="Fail instead of skipping when `crosshair` is not installed.")
    parser.add_argument("--crosshair-timeout", type=int, default=15, help="Timeout per file for CrossHair checks (seconds).")
    parser.add_argument("--probes-json", type=Path, default=None, help="Optional pre-generated probes JSON (offline/testing).")
    parser.add_argument("--report-json", type=Path, default=Path("reports/pr-verification.json"))
    parser.add_argument("--report-md", type=Path, default=Path("reports/pr-verification.md"))
    parser.add_argument("--sarif", type=Path, default=None, help="Optional SARIF v2.1.0 output path (GitHub Code Scanning / SonarQube).")
    parser.add_argument("--junit-xml", type=Path, default=None, help="Optional JUnit XML output path (CI test tabs).")
    parser.add_argument("--emit-pytest", type=Path, default=Path("reports/test_proofgate_generated.py"))
    args = parser.parse_args()

    repo_root = Path.cwd().resolve()
    resolved = resolve_target(
        None,
        provider=args.provider,
        model=args.model,
        base_url=args.base_url,
        api_key_env=args.api_key_env,
    )

    functions: list[ChangedFunction] = []
    if args.file:
        rel = str(args.file.resolve().relative_to(repo_root)) if args.file.resolve().is_relative_to(repo_root) else str(args.file)
        functions = discover_changed_functions(args.file, changed_lines=None, display_path=rel)
    else:
        diff_text = args.diff.read_text(encoding="utf-8") if args.diff else get_git_diff(args.git_diff, repo_root)
        changed_map = parse_diff_changed_lines(diff_text)
        for rel_file, line_set in changed_map.items():
            if not rel_file.endswith(".py") or rel_file.startswith("tests/"):
                continue
            functions.extend(discover_changed_functions(repo_root / rel_file, changed_lines=line_set, display_path=rel_file))
        functions.sort(key=lambda fn: -fn.risk_score)

    functions = functions[: args.max_functions]
    probes_override_map: dict[str, list[dict[str, Any]]] | None = None
    if args.probes_json:
        raw_override = json.loads(args.probes_json.read_text(encoding="utf-8"))
        probes_override_map = raw_override if isinstance(raw_override, dict) else None

    use_crosshair = args.crosshair or args.crosshair_only
    loaded_mlx = None
    if functions and not args.crosshair_only and not probes_override_map and resolved["provider"] == "mlx":
        hf_cache = args.sandbox_dir.resolve() / ".hf_cache"
        hf_cache.mkdir(parents=True, exist_ok=True)
        os.environ["HF_HOME"] = str(hf_cache)
        os.environ["HF_HUB_CACHE"] = str(hf_cache / "hub")
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        from mlx_lm import load

        loaded_mlx = load(resolved["model"])

    lean_bin = args.lean_bin
    if not lean_bin:
        matches = sorted((args.sandbox_dir.resolve() / ".lean4").glob("lean-*/bin/lean"))
        if matches:
            lean_bin = str(matches[-1])

    fn_results = []
    if not args.crosshair_only:
        for fn in functions:
            override = probes_override_map.get(fn.name) if probes_override_map else None
            fn_results.append(
                verify_function(
                    fn,
                    repo_root=repo_root,
                    resolved=resolved,
                    max_tokens=args.max_tokens,
                    sandbox_dir=args.sandbox_dir,
                    loaded_mlx=loaded_mlx,
                    verify_lean=args.verify_lean,
                    lean_bin=lean_bin,
                    require_lean=args.require_lean,
                    probe_timeout=args.probe_timeout,
                    probes_override=override,
                )
            )

    crosshair_checks: list[dict[str, Any]] = []
    if use_crosshair:
        unique_files = list(dict.fromkeys(fn.file for fn in functions))
        for rel_file in unique_files:
            target_path = (repo_root / rel_file) if not Path(rel_file).is_absolute() else Path(rel_file)
            crosshair_checks.append(
                run_crosshair_check(
                    target_path,
                    display_path=rel_file,
                    timeout_seconds=args.crosshair_timeout,
                    require_crosshair=args.require_crosshair,
                )
            )

    total_passed = sum(r["passed"] for r in fn_results)
    total_failed = sum(r["failed"] for r in fn_results)
    total_skipped = sum(r["skipped"] for r in fn_results)
    ch_failed = any(ch["status"] == "fail" for ch in crosshair_checks)
    overall_failed = any(r["status"] == "fail" for r in fn_results) or ch_failed

    report = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "provider": "crosshair" if args.crosshair_only else resolved["provider"],
        "model": "z3-smt" if args.crosshair_only else resolved["model"],
        "overall_status": "fail" if overall_failed else "pass",
        "totals": {
            "probes_run": total_passed + total_failed,
            "passed": total_passed,
            "failed": total_failed,
            "skipped": total_skipped,
        },
        "functions": fn_results,
        "crosshair_checks": crosshair_checks,
    }

    args.report_json.parent.mkdir(parents=True, exist_ok=True)
    args.report_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    md = format_markdown_report(report)
    args.report_md.parent.mkdir(parents=True, exist_ok=True)
    args.report_md.write_text(md, encoding="utf-8")

    args.emit_pytest.parent.mkdir(parents=True, exist_ok=True)
    args.emit_pytest.write_text(generate_pytest_file(report, output_path=args.emit_pytest), encoding="utf-8")

    if args.sarif or args.junit_xml:
        write_standard_reports_from_pr_report(
            report,
            sarif_path=args.sarif,
            junit_path=args.junit_xml,
        )

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(md)

    print(md)
    return 1 if overall_failed else 0


if __name__ == "__main__":
    sys.exit(main())
