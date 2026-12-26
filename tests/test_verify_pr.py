"""Unit tests for scripts/verify_pr.py (offline, no GPU or model download required)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "verify_pr.py"

spec = importlib.util.spec_from_file_location("verify_pr", SCRIPT_PATH)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
sys.modules["verify_pr"] = mod
spec.loader.exec_module(mod)


def test_parse_diff_changed_lines():
    diff = """diff --git a/demo/pr_examples/pricing_bug.py b/demo/pr_examples/pricing_bug.py
--- a/demo/pr_examples/pricing_bug.py
+++ b/demo/pr_examples/pricing_bug.py
@@ -16,0 +17,2 @@
+    discounted = subtotal * (1.0 - discount_pct / 100.0) - coupon_amount
+    return round(discounted * (1.0 + tax_rate), 2)
"""
    changed = mod.parse_diff_changed_lines(diff)
    assert changed["demo/pr_examples/pricing_bug.py"] == {17, 18}


def test_discover_changed_functions_ranks_and_filters():
    target = ROOT / "demo" / "pr_examples" / "pricing_bug.py"
    fns = mod.discover_changed_functions(target, changed_lines={17})
    assert len(fns) == 1
    assert fns[0].name == "calculate_checkout_total"
    assert fns[0].risk_score >= 5


def test_safe_expression_blocks_dangerous_code():
    assert mod.is_safe_expression("result >= 0")[0] is True
    assert mod.is_safe_expression("__import__('os').system('ls')")[0] is False
    assert mod.is_safe_expression("open('/etc/passwd').read()")[0] is False
    assert mod.is_safe_expression("os.remove('x')")[0] is False
    assert mod.is_safe_expression("eval('1+1')")[0] is False
    assert mod.is_safe_expression("result.__class__.__mro__")[0] is False


def test_execute_probe_catches_real_pricing_bug():
    target = ROOT / "demo" / "pr_examples" / "pricing_bug.py"
    res = mod.execute_probe_subprocess(
        target,
        "calculate_checkout_total",
        {
            "name": "stacked_discount_cannot_go_negative",
            "category": "stacking",
            "args": [100.0, 50.0, 80.0, 0.1],
            "kwargs": {},
            "expect_exception": None,
            "invariant": "result >= 0",
        },
    )
    assert res["status"] == "fail"
    assert "invariant violated" in res["reason"]


def test_execute_probe_passes_on_fixed_pricing():
    target = ROOT / "demo" / "pr_examples" / "pricing_fixed.py"
    res_ok = mod.execute_probe_subprocess(
        target,
        "calculate_checkout_total",
        {
            "name": "stacked_discount_clamped_to_zero",
            "category": "stacking",
            "args": [100.0, 50.0, 80.0, 0.1],
            "kwargs": {},
            "expect_exception": None,
            "invariant": "result >= 0",
        },
    )
    assert res_ok["status"] == "pass"

    res_exc = mod.execute_probe_subprocess(
        target,
        "calculate_checkout_total",
        {
            "name": "rejects_negative_subtotal",
            "category": "negative",
            "args": [-10.0],
            "kwargs": {},
            "expect_exception": "ValueError",
            "invariant": None,
        },
    )
    assert res_exc["status"] == "pass"


def test_execute_probe_blocks_unsafe_invariant():
    target = ROOT / "demo" / "pr_examples" / "pricing_fixed.py"
    res = mod.execute_probe_subprocess(
        target,
        "calculate_checkout_total",
        {
            "name": "evil_probe",
            "category": "malformed",
            "args": [10.0],
            "kwargs": {},
            "expect_exception": None,
            "invariant": "open('/etc/passwd') is not None",
        },
    )
    assert res["status"] == "skipped"
    assert "unsafe invariant blocked" in res["reason"]


def test_extract_json_object_from_fenced_output():
    raw = """Here is the verification plan:
```json
{"summary": "checks bounds", "probes": [{"name": "ok", "args": [10], "invariant": "result >= 0"}]}
```
Done."""
    parsed = mod.extract_json_object(raw)
    assert parsed is not None
    assert parsed["summary"] == "checks bounds"
    assert len(parsed["probes"]) == 1


def test_generate_pytest_file_compiles():
    report = {
        "functions": [
            {
                "function": {"file": "demo/pr_examples/pricing_bug.py", "name": "calculate_checkout_total"},
                "probes": [
                    {
                        "name": "non_negative",
                        "args": [100.0, 50.0, 80.0, 0.1],
                        "kwargs": {},
                        "expect_exception": None,
                        "invariant": "result >= 0",
                        "status": "fail",
                    }
                ],
            }
        ]
    }
    code = mod.generate_pytest_file(report)
    compile(code, "test_proofgate_generated.py", "exec")
    assert "assert (result >= 0)" in code


def test_run_crosshair_skips_when_missing(monkeypatch):
    import subprocess as _sp  # noqa: F401
    monkeypatch.setattr(mod.shutil, "which", lambda _: None)
    res = mod.run_crosshair_check(ROOT / "demo" / "pr_examples" / "pricing_bug.py")
    assert res["status"] == "skipped"
    assert "crosshair-tool" in res["reason"]


def test_run_crosshair_fails_when_required_and_missing(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda _: None)
    res = mod.run_crosshair_check(
        ROOT / "demo" / "pr_examples" / "pricing_bug.py",
        require_crosshair=True,
    )
    assert res["status"] == "fail"


def test_run_crosshair_parses_counterexample(monkeypatch):
    import subprocess as _sp

    monkeypatch.setattr(mod.shutil, "which", lambda _: "/usr/local/bin/crosshair")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: _sp.CompletedProcess(
            a[0],
            1,
            "demo/pr_examples/pricing_bug.py:6: error: false when calling calculate_checkout_total(0.0, 0.0, 1.0, 0.0)\n",
            "",
        ),
    )
    res = mod.run_crosshair_check(
        ROOT / "demo" / "pr_examples" / "pricing_bug.py",
        display_path="demo/pr_examples/pricing_bug.py",
    )
    assert res["status"] == "fail"
    assert len(res["issues"]) == 1
    assert res["issues"][0]["line"] == 6
    assert "false when calling" in res["issues"][0]["message"]


def test_run_crosshair_passes_clean(monkeypatch):
    import subprocess as _sp

    monkeypatch.setattr(mod.shutil, "which", lambda _: "/usr/local/bin/crosshair")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: _sp.CompletedProcess(a[0], 0, "", ""),
    )
    res = mod.run_crosshair_check(ROOT / "demo" / "pr_examples" / "pricing_fixed.py")
    assert res["status"] == "pass"
    assert res["issues"] == []
