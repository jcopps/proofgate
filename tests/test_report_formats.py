"""Unit tests for scripts/report_formats.py (SARIF v2.1.0 & JUnit XML)."""

from __future__ import annotations

import importlib.util
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "report_formats.py"

spec = importlib.util.spec_from_file_location("report_formats", SCRIPT_PATH)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
sys.modules["report_formats"] = mod
spec.loader.exec_module(mod)


def _sample_pr_report() -> dict:
    return {
        "functions": [
            {
                "function": {
                    "file": "demo/pr_examples/pricing_bug.py",
                    "name": "calculate_checkout_total",
                    "lineno": 6,
                },
                "probes": [
                    {
                        "name": "negative_discount",
                        "category": "negative",
                        "args": [],
                        "kwargs": {"subtotal": 100, "discount_pct": 150},
                        "invariant": "result >= 0",
                        "result": "-50.0",
                        "status": "fail",
                        "reason": "invariant violated: `result >= 0` failed for result=-50.0",
                    },
                    {
                        "name": "normal_checkout",
                        "category": "normal",
                        "args": [],
                        "kwargs": {"subtotal": 100, "discount_pct": 10},
                        "invariant": "result >= 0",
                        "result": "90.0",
                        "status": "pass",
                    },
                ],
                "lean_check": {
                    "status": "failed",
                    "results": [
                        {
                            "source": "calculate_checkout_total:pr_spec#block-1",
                            "status": "failed",
                            "forbidden_tokens": ["sorry"],
                            "reason": "Rejected unverified/unsafe Lean token(s): sorry",
                        }
                    ],
                },
            }
        ]
    }


def test_build_sarif_v210_structure():
    findings, _ = mod.extract_pr_report_records(_sample_pr_report())
    sarif = mod.build_sarif(findings)
    assert sarif["version"] == "2.1.0"
    assert "sarif-2.1.0" in sarif["$schema"]
    run = sarif["runs"][0]
    assert run["tool"]["driver"]["name"] == "proofgate"
    rule_ids = {r["id"] for r in run["tool"]["driver"]["rules"]}
    assert rule_ids == {"PG010", "PG020"}
    assert len(run["results"]) == 2
    first_loc = run["results"][0]["locations"][0]["physicalLocation"]
    assert first_loc["artifactLocation"]["uri"] == "demo/pr_examples/pricing_bug.py"
    assert first_loc["region"]["startLine"] == 6


def test_build_junit_xml_valid():
    _, cases = mod.extract_pr_report_records(_sample_pr_report())
    xml_text = mod.build_junit_xml(cases, suite_name="proofgate-pr")
    root = ET.fromstring(xml_text)
    assert root.tag == "testsuites"
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.attrib["tests"] == "3"
    assert suite.attrib["failures"] == "2"


def test_write_standard_reports_creates_files(tmp_path):
    sarif_path = tmp_path / "proofgate.sarif"
    junit_path = tmp_path / "proofgate-junit.xml"
    mod.write_standard_reports_from_pr_report(
        _sample_pr_report(),
        sarif_path=sarif_path,
        junit_path=junit_path,
    )
    assert json.loads(sarif_path.read_text())["version"] == "2.1.0"
    ET.fromstring(junit_path.read_text())


def test_sarif_and_junit_emit_pg013_for_crosshair():
    report = {
        "functions": [],
        "crosshair_checks": [
            {
                "file": "demo/pr_examples/pricing_bug.py",
                "status": "fail",
                "issues": [
                    {
                        "line": 6,
                        "severity": "error",
                        "message": "false when calling calculate_checkout_total(0.0, 0.0, 1.0, 0.0)",
                    }
                ],
            }
        ],
    }
    findings, cases = mod.extract_pr_report_records(report)
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "PG013"
    assert findings[0]["line"] == 6
    assert len(cases) == 1
    assert cases[0]["status"] == "fail"
    assert cases[0]["rule_id"] == "PG013"
