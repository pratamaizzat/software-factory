"""Unit tests for skills/intake/scripts/render_intake.py (v2 contract)."""

from __future__ import annotations

import copy
import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "skills"
    / "intake"
    / "scripts"
    / "render_intake.py"
)
SPEC = importlib.util.spec_from_file_location("render_intake", SCRIPT_PATH)
assert SPEC and SPEC.loader
render_intake = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(render_intake)


def _sample_handoff() -> dict:
    return {
        "issue_number": "#39",
        "issue_title": "[Bug]: Expired OPC-UA session is never replaced",
        "issue_url": "https://github.com/acme/demo/issues/39",
        "issue_type": "Bug",
        "verified_at_commit": "abc1234",
        "raw_issue_body": "Full raw body with 0x80250000.",
        "comments": [],
        "summary_issue_comment": None,
        "problem_statement": "Expired sessions stay cached and break reads/writes until restart.",
        "repro_steps": ["Read once.", "Wait 75s.", "Read again."],
        "expected_behavior": "Gateway discards dead session and reconnects once.",
        "actual_behavior": "Every call fails with BadSessionIdInvalid until restart.",
        "environment": "0.2.1, Linux x86_64",
        "codebase_evidence": {
            "status": "verified_in_codebase",
            "affected_locations": [
                {
                    "path": "crates/gate-outbound/src/opcua/client.rs",
                    "symbol": "is_session_level_healthy_error",
                    "line_range": "L210-L235",
                    "observation": "Matches substring ServiceFault.",
                }
            ],
            "recent_related_commits": [],
        },
        "constraints": ["Preserve valid transport retry behavior."],
        "author_suggestions": ["Check dead status codes before substring match."],
        "scope": {
            "in_scope": ["Reconnect on expired session/channel status codes."],
            "out_of_scope": ["Changing write retry policy for ambiguous TCP drops (#43)."],
        },
        "related_issues": [
            {
                "issue_number": "#43",
                "relation": "adjacent_code_area",
                "note": "Also edits execute_write.",
            }
        ],
        "open_decisions": [
            {
                "question": "Proactively replace idle sessions using revised_session_timeout?",
                "options": ["Reactive only", "Reactive + proactive idle check"],
            }
        ],
    }


def _sample_payload() -> dict:
    return {
        "repository": "acme/demo",
        "verified_at_commit": "abc1234",
        "filters": {"state": "OPEN", "label": "factory", "sort": "asc"},
        "pagination": {
            "limit": 10,
            "page_size": 10,
            "cursor": None,
            "has_next_page": False,
            "end_cursor": None,
        },
        "summary": {
            "total_matched": 4,
            "solve": 1,
            "skip": 1,
            "close": 1,
            "needs_info": 1,
            "duplicate_scope_count": 0,
            "recommended_issue": "#39",
            "findings": "One issue ready to solve, one awaiting info, one duplicate to close, and one already in progress.",
        },
        "issues": [
            {
                "issue_number": "#39",
                "number": 39,
                "issue_title": "[Bug]: Expired OPC-UA session is never replaced",
                "issue_url": "https://github.com/acme/demo/issues/39",
                "issue_type": "Bug",
                "disposition": "solve",
                "recommendation": True,
                "priority_rank": 1,
                "recommendation_reason": "Breaks all reads and approved writes until restart.",
                "finding_summary": "Dead session status codes are treated as healthy.",
                "duplicate_scope": [],
                "total_issue_comment": 0,
                "summary_issue_comment": None,
            },
            {
                "issue_number": "#40",
                "number": 40,
                "issue_title": "[Bug]: healthy only reflects circuit-breaker state",
                "issue_url": "https://github.com/acme/demo/issues/40",
                "issue_type": "Bug",
                "disposition": "needs_info",
                "finding_summary": "Unclear whether to break API schema or document breaker semantics.",
                "duplicate_scope": [],
                "total_issue_comment": 0,
                "summary_issue_comment": None,
                "needs_info_status": "posted",
                "missing_info": ["Keep breaker-only semantics or introduce unknown state?"],
                "comment_body": "<!-- software-factory:needs-info:v1 -->\n1. Which contract do you want?",
                "comment_url": "https://github.com/acme/demo/issues/40#issuecomment-10",
                "label_applied": True,
            },
            {
                "issue_number": "#41",
                "number": 41,
                "issue_title": "[Bug]: Active work already started",
                "issue_url": "https://github.com/acme/demo/issues/41",
                "issue_type": "Bug",
                "disposition": "skip",
                "finding_summary": "Already linked to an active fix branch.",
                "duplicate_scope": [],
                "total_issue_comment": 0,
                "summary_issue_comment": None,
                "skip_reason": "Linked PR/Branch (branch:fix/41)",
            },
            {
                "issue_number": "#42",
                "number": 42,
                "issue_title": "[Bug]: Duplicate of expired session",
                "issue_url": "https://github.com/acme/demo/issues/42",
                "issue_type": "Bug",
                "disposition": "close",
                "finding_summary": "Same root cause as #39.",
                "duplicate_scope": [],
                "total_issue_comment": 0,
                "summary_issue_comment": None,
                "close_reason": "duplicate_open",
                "close_evidence": {
                    "duplicate_of": "#39",
                    "pr_or_commit": None,
                    "codebase_locations": ["crates/gate-outbound/src/opcua/client.rs:L210-L235"],
                    "explanation": "Reports the identical BadSessionIdInvalid caching bug as #39.",
                },
            },
        ],
        "spec_handoff": _sample_handoff(),
    }


class TestV2ValidationAndNormalization(unittest.TestCase):
    def test_valid_v2_payload_passes(self) -> None:
        payload = render_intake.normalize_intake_payload(_sample_payload())
        self.assertEqual(render_intake.validate_intake_payload(payload), [])

    def test_normalization_orders_by_disposition_and_populates_summary(self) -> None:
        raw = _sample_payload()
        raw["issues"].reverse()
        raw["issues"][0]["duplicate_scope"] = [
            {"issue_number": "#39", "relation": "similar_bug", "reason": "Same bug"}
        ]
        raw["issues"][3]["duplicate_scope"] = [
            {"issue_number": "#42", "relation": "similar_bug", "reason": "Same bug"}
        ]
        raw["summary"] = {"findings": "Summary text."}
        normalized = render_intake.normalize_intake_payload(raw)
        self.assertEqual(
            [i["disposition"] for i in normalized["issues"]],
            ["solve", "needs_info", "close", "skip"],
        )
        self.assertEqual(normalized["summary"]["total_matched"], 4)
        self.assertEqual(normalized["summary"]["duplicate_scope_count"], 1)
        self.assertEqual(normalized["summary"]["recommended_issue"], "#39")
        self.assertEqual(render_intake.validate_intake_payload(normalized), [])

    def test_close_requires_citation(self) -> None:
        payload = _sample_payload()
        payload["issues"][3]["close_evidence"] = {
            "duplicate_of": None,
            "pr_or_commit": None,
            "codebase_locations": [],
            "explanation": "Looks like a dup.",
        }
        errors = render_intake.validate_intake_payload(payload)
        self.assertTrue(any("close_evidence" in e and "cite" in e for e in errors))

    def test_needs_info_posted_requires_marker(self) -> None:
        payload = _sample_payload()
        payload["issues"][1]["comment_body"] = "Missing marker text."
        errors = render_intake.validate_intake_payload(payload)
        self.assertTrue(any("marker" in e for e in errors))

    def test_actionable_hints_for_close_evidence_comment_body_and_label_applied(self) -> None:
        payload = _sample_payload()
        payload["issues"][1]["comment_body"] = None
        payload["issues"][1]["label_applied"] = "yes"
        payload["issues"][3]["close_evidence"] = ["src/app.py:1"]
        errors = render_intake.validate_intake_payload(payload)
        self.assertTrue(any("close_evidence" in e and "Hint:" in e for e in errors))
        self.assertTrue(any("comment_body" in e and "Hint:" in e for e in errors))
        self.assertTrue(any("label_applied" in e and "Hint:" in e for e in errors))

    def test_needs_info_draft_validation_and_markdown(self) -> None:
        payload = _sample_payload()
        payload["issues"][1]["needs_info_status"] = "draft"
        payload["issues"][1]["label_applied"] = False
        payload["issues"][1]["comment_url"] = None
        payload["issues"][1]["comment_body"] = (
            "<!-- software-factory:needs-info:v1 -->\n1. Should `healthy` keep breaker semantics?"
        )
        self.assertEqual(render_intake.validate_intake_payload(payload), [])
        md = render_intake.render_intake_markdown(payload)
        self.assertIn("Status: draft | Label: no", md)
        self.assertIn("Draft comment:", md)
        self.assertIn("Should `healthy` keep breaker semantics?", md)

        bad_label = copy.deepcopy(payload)
        bad_label["issues"][1]["label_applied"] = True
        self.assertTrue(
            any("label_applied" in e for e in render_intake.validate_intake_payload(bad_label))
        )

        bad_url = copy.deepcopy(payload)
        bad_url["issues"][1]["comment_url"] = "https://github.com/acme/demo/issues/40#c1"
        self.assertTrue(
            any("comment_url" in e for e in render_intake.validate_intake_payload(bad_url))
        )

    def test_non_solve_cannot_be_recommended(self) -> None:
        payload = _sample_payload()
        payload["issues"][1]["recommendation"] = True
        errors = render_intake.validate_intake_payload(payload)
        self.assertTrue(any("cannot have `recommendation: true`" in e for e in errors))

    def test_spec_handoff_validation_rules(self) -> None:
        bad_issue = _sample_payload()
        bad_issue["spec_handoff"]["issue_number"] = "#40"
        self.assertTrue(
            any("spec_handoff.issue_number" in e for e in render_intake.validate_intake_payload(bad_issue))
        )

        missing_commit = _sample_payload()
        missing_commit["verified_at_commit"] = None
        missing_commit["spec_handoff"]["verified_at_commit"] = None
        self.assertTrue(
            any("verified_at_commit" in e for e in render_intake.validate_intake_payload(missing_commit))
        )

        external_ok = _sample_payload()
        external_ok["verified_at_commit"] = None
        external_ok["spec_handoff"]["verified_at_commit"] = None
        external_ok["spec_handoff"]["codebase_evidence"]["status"] = "not_checked_external_repo"
        self.assertEqual(render_intake.validate_intake_payload(external_ok), [])

        missing_raw = _sample_payload()
        del missing_raw["spec_handoff"]["raw_issue_body"]
        self.assertTrue(
            any("raw_issue_body" in e for e in render_intake.validate_intake_payload(missing_raw))
        )

        missing_scope = _sample_payload()
        missing_scope["spec_handoff"]["scope"]["in_scope"] = []
        self.assertTrue(
            any("in_scope" in e for e in render_intake.validate_intake_payload(missing_scope))
        )

        eng_owner_ok = _sample_payload()
        eng_owner_ok["spec_handoff"]["open_decisions"][0]["owner"] = "engineering"
        self.assertEqual(render_intake.validate_intake_payload(eng_owner_ok), [])

        for bad_owner in ("author", "product"):
            bad = _sample_payload()
            bad["spec_handoff"]["open_decisions"][0]["owner"] = bad_owner
            errs = render_intake.validate_intake_payload(bad)
            self.assertTrue(any("owner" in e and "needs_info" in e for e in errs))

    def test_zero_solve_issues_requires_null_handoff_and_recommended(self) -> None:
        payload = {
            "repository": "acme/demo",
            "verified_at_commit": None,
            "filters": {},
            "pagination": {"has_next_page": False, "end_cursor": None},
            "summary": {
                "total_matched": 0,
                "solve": 0,
                "skip": 0,
                "close": 0,
                "needs_info": 0,
                "duplicate_scope_count": 0,
                "recommended_issue": None,
                "findings": "No issues matched.",
            },
            "issues": [],
            "spec_handoff": None,
        }
        self.assertEqual(render_intake.validate_intake_payload(payload), [])
        md = render_intake.render_intake_markdown(payload)
        self.assertIn("- Recommended first: None", md)
        self.assertIn("## Issues\n\nNone", md)
        self.assertIn("## Needs Info\n\nNone", md)
        self.assertIn("## Recommend Close\n\nNone", md)
        self.assertIn("## Skipped\n\nNone", md)


class TestV2MarkdownAndCli(unittest.TestCase):
    def test_render_markdown_all_sections(self) -> None:
        payload = _sample_payload()
        md = render_intake.render_intake_markdown(payload)
        for heading in (
            "## Summary",
            "### Findings",
            "## Issues",
            "## Needs Info",
            "## Recommend Close",
            "## Skipped",
            "## Spec Handoff",
        ):
            self.assertIn(heading, md)
        self.assertIn("Issue number: #39 (recommend)", md)
        self.assertIn("- #40 —", md)
        self.assertIn("Status: posted | Label: yes", md)
        self.assertIn("- #42 —", md)
        self.assertIn("duplicate of #39", md)
        self.assertIn("- #41 —", md)
        self.assertIn("Linked PR/Branch (branch:fix/41)", md)
        self.assertIn("Proactively replace idle sessions", md)

    def test_cli_handoff_out_and_validation(self) -> None:
        raw = json.dumps(_sample_payload())
        with tempfile.TemporaryDirectory() as tmp:
            handoff_file = pathlib.Path(tmp) / ".factory" / "runs" / "intake-handoff.json"
            res = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "--format",
                    "markdown",
                    "--handoff-out",
                    str(handoff_file),
                ],
                input=raw,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("## Spec Handoff", res.stdout)
            self.assertTrue(handoff_file.is_file())
            written = json.loads(handoff_file.read_text(encoding="utf-8"))
            self.assertEqual(written["issue_number"], "#39")
            self.assertEqual(written["raw_issue_body"], "Full raw body with 0x80250000.")

        bad = copy.deepcopy(_sample_payload())
        bad["issues"][0]["recommendation"] = False
        res_err = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--validate-only"],
            input=json.dumps(bad),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_err.returncode, 1)
        self.assertIn("validation failed:", res_err.stderr)

    def test_example_flag_outputs_valid_payload_and_hints(self) -> None:
        ex_res = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--example"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ex_res.returncode, 0, ex_res.stderr)
        ex_payload = json.loads(ex_res.stdout)
        self.assertEqual(render_intake.validate_intake_payload(ex_payload), [])

        bad = copy.deepcopy(ex_payload)
        bad["summary"]["total_matched"] = 99
        errs = render_intake.validate_intake_payload(bad)
        self.assertTrue(any("Hint:" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
