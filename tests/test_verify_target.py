"""Unit tests for scripts/verify_target.py (no GPU, network, or Lean required)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "verify_target.py"

spec = importlib.util.spec_from_file_location("verify_target", SCRIPT_PATH)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
sys.modules["verify_target"] = mod
spec.loader.exec_module(mod)


SAMPLE_DIFF = """diff --git a/pkg/auth/rate_limit.go b/pkg/auth/rate_limit.go
index 1111111..2222222 100644
--- a/pkg/auth/rate_limit.go
+++ b/pkg/auth/rate_limit.go
@@ -1,3 +1,5 @@
 func Allow(count int, limit int) bool {
-    return count <= limit
+    return count < limit
 }
diff --git a/src/utils/slug.ts b/src/utils/slug.ts
new file mode 100644
--- /dev/null
+++ b/src/utils/slug.ts
@@ -0,0 +1,3 @@
+export function slugify(s: string): string {
+  return s.trim().toLowerCase();
+}
"""


def test_detect_languages_from_files_and_diff():
    assert mod.detect_language_from_path("foo/bar.py") == "python"
    assert mod.detect_language_from_path("web/app.ts") == "typescript"
    assert mod.detect_language_from_path("web/app.mjs") == "javascript"
    assert mod.detect_language_from_path("cmd/main.go") == "go"
    assert mod.detect_language_from_path("README.md") == "unknown"

    langs = mod.detect_languages([], SAMPLE_DIFF)
    assert langs == ["go", "typescript"]
    assert mod.extract_diff_files(SAMPLE_DIFF) == ["pkg/auth/rate_limit.go", "src/utils/slug.ts"]


def test_build_generic_prompt_tailors_fuzz_guidance():
    py_prompt = mod.build_generic_prompt(
        target_label="auth.py",
        content="def ok(x): return x > 0",
        languages=["python"],
        is_diff=False,
    )
    assert "hypothesis" in py_prompt
    assert "LEAN 4 SPECIFICATION" in py_prompt
    assert "ZERO `sorry`" in py_prompt

    go_prompt = mod.build_generic_prompt(
        target_label="git diff HEAD~1",
        content=SAMPLE_DIFF,
        languages=["go", "typescript"],
        is_diff=True,
    )
    assert "testing/quick" in go_prompt or "Fuzz" in go_prompt
    assert "```diff" in go_prompt


def test_build_generic_prompt_truncates_large_input():
    big = "x" * 200
    prompt = mod.build_generic_prompt(
        target_label="big.py",
        content=big,
        languages=["python"],
        is_diff=False,
        max_content_chars=50,
    )
    assert "[truncated]" in prompt


def test_run_fuzz_file_python_pass(tmp_path):
    test_file = tmp_path / "test_prop.py"
    test_file.write_text("def test_always_true():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    res = mod.run_fuzz_file(test_file)
    assert res["status"] == "passed"
    assert res["runner"] == "pytest"


def test_run_fuzz_file_skips_when_hypothesis_missing(tmp_path, monkeypatch):
    test_file = tmp_path / "test_hyp.py"
    test_file.write_text(
        "from hypothesis import given, strategies as st\n"
        "@given(st.integers())\n"
        "def test_id(x): assert x == x\n",
        encoding="utf-8",
    )
    real_run = mod.subprocess.run

    def fake_run(cmd, *a, **kw):
        if cmd == [sys.executable, "-c", "import hypothesis"]:
            return subprocess.CompletedProcess(cmd, 1, "", "ModuleNotFoundError")
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    res = mod.run_fuzz_file(test_file)
    assert res["status"] == "skipped"
    assert "hypothesis" in res["reason"]


def test_run_fuzz_file_missing_returns_failed(tmp_path):
    res = mod.run_fuzz_file(tmp_path / "nope.py")
    assert res["status"] == "failed"


def test_run_generated_python_fuzz_skips_without_hypothesis():
    res = mod.run_generated_python_fuzz("No code blocks here.")
    assert res["status"] == "skipped"


def test_compute_overall_status_strict_vs_default():
    skipped = {"status": "skipped"}
    passed = {"status": "passed"}
    failed = {"status": "failed"}

    assert (
        mod.compute_overall_status(
            model_analysis=None, lean_spec=skipped, lean_model_blocks=None, fuzz_result=passed
        )
        == "passed"
    )
    assert (
        mod.compute_overall_status(
            model_analysis=None,
            lean_spec=skipped,
            lean_model_blocks=None,
            fuzz_result=passed,
            strict=True,
        )
        == "failed"
    )
    assert (
        mod.compute_overall_status(
            model_analysis=None, lean_spec=passed, lean_model_blocks=failed, fuzz_result=passed
        )
        == "failed"
    )


def test_cli_prompt_only_with_file_and_spec(tmp_path):
    report_path = tmp_path / "report.json"
    md_path = tmp_path / "report.md"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--file",
            str(ROOT / "demo" / "good_email_validator.py"),
            "--spec",
            str(ROOT / "demo" / "lean" / "good_email_spec.lean"),
            "--prompt-only",
            "--report",
            str(report_path),
            "--markdown-report",
            str(md_path),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["languages"] == ["python"]
    assert data["overall_status"] == "passed"
    assert data["lean_spec"]["status"] in ("passed", "skipped")
    assert "proofgate Target Gate: **PASSED**" in md_path.read_text(encoding="utf-8")


def test_cli_prompt_only_with_stdin_diff(tmp_path):
    report_path = tmp_path / "diff-report.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--diff",
            "-",
            "--prompt-only",
            "--report",
            str(report_path),
        ],
        input=SAMPLE_DIFF,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["is_diff"] is True
    assert data["languages"] == ["go", "typescript"]
    assert data["diff_files"] == ["pkg/auth/rate_limit.go", "src/utils/slug.ts"]
