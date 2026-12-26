"""Unit tests for scripts/verify_lean.py (no Lean toolchain required)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "verify_lean.py"

spec = importlib.util.spec_from_file_location("verify_lean", SCRIPT_PATH)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
sys.modules["verify_lean"] = mod
spec.loader.exec_module(mod)


def test_extract_lean_blocks():
    text = """
Some explanation.
```lean4
theorem ok : 1 + 1 = 2 := by decide
```
And another:
```lean
def x : Nat := 3
```
"""
    blocks = mod.extract_lean_blocks(text)
    assert len(blocks) == 2
    assert "theorem ok" in blocks[0]
    assert "def x" in blocks[1]


def test_forbidden_tokens_rejected_even_without_lean():
    src = "theorem bad : 1 = 2 := by\n  sorry\n"
    res = mod.verify_lean_source(src, lean_bin=None)
    assert res["status"] == "failed"
    assert "sorry" in res["forbidden_tokens"]


def test_comments_and_strings_do_not_trigger_false_positives():
    src = """
-- We must never use sorry or admit here.
/- Nested /- comment with sorry -/ still safe -/
def msg : String := "no sorry here"
theorem ok : 1 + 1 = 2 := by decide
"""
    assert mod.find_forbidden_tokens(src) == []


def test_axiom_and_unsafe_detected():
    assert "axiom" in mod.find_forbidden_tokens("axiom cheat : False\n")
    assert "unsafe" in mod.find_forbidden_tokens("unsafe def f : Nat := 0\n")
    assert "implemented_by" in mod.find_forbidden_tokens("@[implemented_by foo] def bar := 1\n")
    assert "extern" in mod.find_forbidden_tokens('@[extern "c_fn"] opaque fn : Nat\n')


def test_verify_skips_when_lean_missing(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda _: None)
    monkeypatch.delenv("LEAN_BIN", raising=False)
    res = mod.verify_lean_source("theorem ok : True := trivial\n")
    assert res["status"] == "skipped"
    assert res["kernel_checked"] is False


def test_verify_fails_when_require_lean_and_missing(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda _: None)
    monkeypatch.delenv("LEAN_BIN", raising=False)
    res = mod.verify_lean_source("theorem ok : True := trivial\n", require_lean=True)
    assert res["status"] == "failed"


def test_verify_passes_with_mock_lean(monkeypatch):
    monkeypatch.setattr(mod, "resolve_lean_bin", lambda _: "/usr/bin/lean")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, "", ""),
    )
    res = mod.verify_lean_source("theorem ok : True := trivial\n")
    assert res["status"] == "passed"
    assert res["kernel_checked"] is True


def test_verify_fails_on_lean_compiler_error(monkeypatch):
    monkeypatch.setattr(mod, "resolve_lean_bin", lambda _: "/usr/bin/lean")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 1, "type mismatch", ""),
    )
    res = mod.verify_lean_source("theorem nope : 1 = 2 := rfl\n")
    assert res["status"] == "failed"
    assert res["kernel_checked"] is True
    assert "type mismatch" in res["compiler_output"]


def test_companion_specs_bad_rejected_and_good_clean():
    bad_res = mod.verify_lean_file(ROOT / "demo" / "lean" / "bad_email_spec.lean", lean_bin=None)
    assert bad_res["status"] == "failed"
    assert "sorry" in bad_res["forbidden_tokens"]

    good_src = (ROOT / "demo" / "lean" / "good_email_spec.lean").read_text(encoding="utf-8")
    assert mod.find_forbidden_tokens(good_src) == []
