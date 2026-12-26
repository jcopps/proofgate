"""Unit tests for the proofgate email validation demo validators."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_demo_runner():
    path = ROOT / "demo" / "run_demo.py"
    spec = importlib.util.spec_from_file_location("run_demo", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_good_email_validator_passes_all_contracts():
    runner = _load_demo_runner()
    res = runner.run_contract_checks(ROOT / "demo" / "good_email_validator.py")
    assert res["status"] == "PASS"
    assert res["passed_count"] == res["total"]
    assert res["failed_count"] == 0


def test_bad_email_validator_fails_contracts():
    runner = _load_demo_runner()
    res = runner.run_contract_checks(ROOT / "demo" / "bad_email_validator.py")
    assert res["status"] == "FAIL"
    assert res["failed_count"] > 0
