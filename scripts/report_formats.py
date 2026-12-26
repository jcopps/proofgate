#!/usr/bin/env python3
"""Standardized static-analysis and CI report emitters for proofgate (stdlib-only).

Formats supported:
  - SARIF v2.1.0 (GitHub Code Scanning, SonarQube, VS Code SARIF Viewer, DefectDojo)
  - JUnit XML (GitHub Actions, GitLab CI, Jenkins, Azure DevOps, CircleCI)

Rule catalog (`PGxxx`, analogous to ruff/SonarQube rule IDs):
  - PG001: llmfit hardware/performance policy threshold breached
  - PG002: model license not in allowed_licenses
  - PG010: executable invariant violated (counterexample found)
  - PG011: unexpected runtime exception or timeout during verification probe
  - PG012: prover model returned no executable probes (refused silent PASS)
  - PG020: forbidden Lean 4 proof hole or bypass token (sorry, admit, native_decide, ...)
  - PG021: Lean 4 kernel/compiler verification error
  - PG030: deterministic contract test failed
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
DEFAULT_TOOL_NAME = "proofgate"
DEFAULT_TOOL_VERSION = "0.1.0"
DEFAULT_INFO_URI = "https://github.com/jcopps/proofgate"

RULES: dict[str, dict[str, str]] = {
    "PG001": {
        "name": "PolicyThresholdFailed",
        "shortDescription": "Model failed hardware fit, memory utilization, or throughput policy.",
        "level": "error",
    },
    "PG002": {
        "name": "LicenseNotAllowed",
        "shortDescription": "Model license is not in the configured allowed_licenses list.",
        "level": "error",
    },
    "PG010": {
        "name": "InvariantViolation",
        "shortDescription": "Executable verification probe violated its expected invariant.",
        "level": "error",
    },
    "PG011": {
        "name": "ProbeRuntimeFailure",
        "shortDescription": "Verification probe raised an unexpected exception or timed out.",
        "level": "error",
    },
    "PG012": {
        "name": "NoExecutableProbes",
        "shortDescription": "Prover model did not emit executable probes; refusing silent pass.",
        "level": "warning",
    },
    "PG013": {
        "name": "CrossHairCounterexample",
        "shortDescription": "CrossHair (Z3 SMT) found a counterexample violating a contract.",
        "level": "error",
    },
    "PG020": {
        "name": "LeanForbiddenToken",
        "shortDescription": "Lean 4 spec or proof contains a forbidden proof hole or bypass token.",
        "level": "error",
    },
    "PG021": {
        "name": "LeanKernelError",
        "shortDescription": "Lean 4 compiler/kernel rejected the theorem or proof.",
        "level": "error",
    },
    "PG030": {
        "name": "ContractTestFailed",
        "shortDescription": "Deterministic contract edge-case test failed.",
        "level": "error",
    },
}


def build_sarif(
    findings: list[dict[str, Any]],
    *,
    tool_name: str = DEFAULT_TOOL_NAME,
    version: str = DEFAULT_TOOL_VERSION,
    info_uri: str = DEFAULT_INFO_URI,
) -> dict[str, Any]:
    """Build a SARIF v2.1.0 dictionary from normalized proofgate findings."""
    used_rule_ids = sorted({f["rule_id"] for f in findings if f.get("rule_id") in RULES})
    rules_payload = [
        {
            "id": rid,
            "name": RULES[rid]["name"],
            "shortDescription": {"text": RULES[rid]["shortDescription"]},
            "defaultConfiguration": {"level": RULES[rid]["level"]},
        }
        for rid in used_rule_ids
    ]

    results_payload: list[dict[str, Any]] = []
    for item in findings:
        rid = item.get("rule_id", "PG010")
        meta = RULES.get(rid, {"level": "error"})
        location: dict[str, Any] = {
            "physicalLocation": {
                "artifactLocation": {"uri": str(item.get("file", "unknown"))},
                "region": {"startLine": max(1, int(item.get("line") or 1))},
            }
        }
        result_obj: dict[str, Any] = {
            "ruleId": rid,
            "level": item.get("level") or meta["level"],
            "message": {"text": str(item.get("message", "Verification failed"))},
            "locations": [location],
        }
        if item.get("properties"):
            result_obj["properties"] = item["properties"]
        results_payload.append(result_obj)

    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": tool_name,
                        "version": version,
                        "informationUri": info_uri,
                        "rules": rules_payload,
                    }
                },
                "results": results_payload,
            }
        ],
    }


def build_junit_xml(
    cases: list[dict[str, Any]],
    *,
    suite_name: str = DEFAULT_TOOL_NAME,
) -> str:
    """Build a JUnit XML string from normalized test case dicts."""
    failures = sum(1 for c in cases if c.get("status") == "fail")
    skipped = sum(1 for c in cases if c.get("status") == "skipped")

    testsuites = ET.Element("testsuites")
    suite = ET.SubElement(
        testsuites,
        "testsuite",
        attrib={
            "name": suite_name,
            "tests": str(len(cases)),
            "failures": str(failures),
            "skipped": str(skipped),
            "errors": "0",
        },
    )

    for case in cases:
        tc = ET.SubElement(
            suite,
            "testcase",
            attrib={
                "classname": str(case.get("classname", suite_name)),
                "name": str(case.get("name", "unnamed")),
            },
        )
        status = case.get("status", "pass")
        if status == "fail":
            fail_el = ET.SubElement(
                tc,
                "failure",
                attrib={
                    "type": str(case.get("rule_id", "PG010")),
                    "message": str(case.get("message", "Verification failed")),
                },
            )
            if case.get("detail"):
                fail_el.text = str(case["detail"])
        elif status == "skipped":
            ET.SubElement(
                tc,
                "skipped",
                attrib={"message": str(case.get("message", "Skipped"))},
            )

    ET.indent(testsuites, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(
        testsuites, encoding="unicode"
    ) + "\n"


def extract_pr_report_records(
    pr_report: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert a `verify_pr.py` JSON report into (sarif_findings, junit_cases)."""
    findings: list[dict[str, Any]] = []
    junit_cases: list[dict[str, Any]] = []

    for fn_res in pr_report.get("functions", []):
        fn = fn_res["function"]
        rel_file = fn["file"]
        line = int(fn.get("lineno") or 1)
        classname = f"{rel_file}::{fn['name']}"

        if fn_res.get("model_error"):
            msg = str(fn_res["model_error"])
            findings.append(
                {
                    "rule_id": "PG012",
                    "file": rel_file,
                    "line": line,
                    "message": f"{fn['name']}: {msg}",
                }
            )
            junit_cases.append(
                {
                    "classname": classname,
                    "name": "probe_discovery",
                    "status": "fail",
                    "rule_id": "PG012",
                    "message": msg,
                }
            )

        for probe in fn_res.get("probes", []):
            status = probe.get("status", "skipped")
            name = str(probe.get("name", "unnamed_probe"))
            reason = str(probe.get("reason", ""))
            if status == "fail":
                rid = "PG011" if ("exception" in reason or "timed out" in reason or "crashed" in reason) else "PG010"
                msg = f"{fn['name']} [{name}]: {reason} (args={probe.get('args')}, kwargs={probe.get('kwargs')})"
                findings.append(
                    {
                        "rule_id": rid,
                        "file": rel_file,
                        "line": line,
                        "message": msg,
                        "properties": {
                            "category": probe.get("category"),
                            "invariant": probe.get("invariant"),
                            "result": probe.get("result"),
                        },
                    }
                )
            junit_cases.append(
                {
                    "classname": classname,
                    "name": name,
                    "status": status,
                    "rule_id": "PG010" if status == "fail" else "",
                    "message": reason,
                    "detail": json.dumps(
                        {
                            "args": probe.get("args"),
                            "kwargs": probe.get("kwargs"),
                            "invariant": probe.get("invariant"),
                            "result": probe.get("result"),
                        }
                    )
                    if status == "fail"
                    else "",
                }
            )

        lean_check = fn_res.get("lean_check")
        if lean_check and lean_check.get("status") == "failed":
            results = lean_check.get("results") or [lean_check]
            for blk in results:
                if blk.get("status") != "failed":
                    continue
                rid = "PG020" if blk.get("forbidden_tokens") else "PG021"
                msg = f"{fn['name']} ({blk.get('source', 'lean')}): {blk.get('reason', 'Lean verification failed')}"
                findings.append(
                    {
                        "rule_id": rid,
                        "file": rel_file,
                        "line": line,
                        "message": msg,
                    }
                )
                junit_cases.append(
                    {
                        "classname": classname,
                        "name": f"lean:{blk.get('source', 'block')}",
                        "status": "fail",
                        "rule_id": rid,
                        "message": msg,
                    }
                )

    for ch in pr_report.get("crosshair_checks", []):
        if ch.get("status") != "fail":
            continue
        rel_file = ch.get("file", "unknown")
        issues = ch.get("issues") or []
        if issues:
            for issue in issues:
                msg = str(issue.get("message", "CrossHair counterexample found"))
                findings.append(
                    {
                        "rule_id": "PG013",
                        "file": rel_file,
                        "line": int(issue.get("line") or 1),
                        "message": msg,
                    }
                )
                junit_cases.append(
                    {
                        "classname": f"{rel_file}::crosshair",
                        "name": f"line_{issue.get('line', 1)}",
                        "status": "fail",
                        "rule_id": "PG013",
                        "message": msg,
                    }
                )
        else:
            msg = str(ch.get("reason") or "CrossHair check failed")
            findings.append(
                {
                    "rule_id": "PG013",
                    "file": rel_file,
                    "line": 1,
                    "message": msg,
                }
            )
            junit_cases.append(
                {
                    "classname": f"{rel_file}::crosshair",
                    "name": "crosshair_check",
                    "status": "fail",
                    "rule_id": "PG013",
                    "message": msg,
                }
            )

    return findings, junit_cases


def write_standard_reports_from_pr_report(
    pr_report: dict[str, Any],
    *,
    sarif_path: Path | None = None,
    junit_path: Path | None = None,
) -> None:
    """Write SARIF v2.1.0 and/or JUnit XML files from a `verify_pr.py` report."""
    findings, junit_cases = extract_pr_report_records(pr_report)
    if sarif_path is not None:
        sarif_path.parent.mkdir(parents=True, exist_ok=True)
        sarif_path.write_text(json.dumps(build_sarif(findings), indent=2) + "\n", encoding="utf-8")
    if junit_path is not None:
        junit_path.parent.mkdir(parents=True, exist_ok=True)
        junit_path.write_text(build_junit_xml(junit_cases, suite_name="proofgate-pr"), encoding="utf-8")
