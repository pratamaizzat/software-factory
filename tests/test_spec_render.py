"""Unit tests for skills/spec-writer/scripts/render_spec.py."""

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
    / "spec-writer"
    / "scripts"
    / "render_spec.py"
)
SPEC = importlib.util.spec_from_file_location("render_spec", SCRIPT_PATH)
assert SPEC and SPEC.loader
rs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rs)


def _sample_spec() -> dict:
    return {
        "schema_version": "1.0",
        "repository": "pratamaizzat/ot-mcp-gate",
        "issue_number": "#39",
        "number": 39,
        "issue_title": "[Bug]: Expired OPC-UA session is never replaced",
        "issue_url": "https://github.com/pratamaizzat/ot-mcp-gate/issues/39",
        "issue_type": "Bug",
        "verified_at_commit": "abc1234",
        "branch": "factory/issue-39",
        "sizing": "bug",
        "problem_statement": (
            "After an OPC-UA session expires on the server, the gateway keeps reusing the "
            "dead session so every read and approved write fails with BadSessionIdInvalid "
            "(0x80250000) until restart."
        ),
        "goals": [
            "Discard expired or invalid OPC-UA sessions/channels instead of returning them to the cache.",
            "Automatically reconnect once and retry the failed read or write on the new session.",
        ],
        "non_goals": [
            "Do not change write retry behavior for ambiguous TCP disconnects (tracked in #43).",
            "Do not introduce a background keep-alive task in this change.",
        ],
        "requirements": {
            "functional": [
                {
                    "id": "FR-1",
                    "ears": (
                        "IF a ServiceFault returns a dead session or channel status code "
                        "(0x80220000, 0x80250000, 0x80260000, 0x80270000, 0x80860000), "
                        "THEN the OPC-UA client SHALL treat the session as unhealthy."
                    ),
                    "rationale": "Prevents dead sessions from being put back into the session slot.",
                },
                {
                    "id": "FR-2",
                    "ears": (
                        "WHEN a cached session fails with a dead session/channel status code, "
                        "the OPC-UA client SHALL discard the session, open a new session, and retry once."
                    ),
                    "rationale": "Restores recovery for both reads and approved HITL writes.",
                },
            ],
            "non_functional": [
                {
                    "id": "NFR-1",
                    "category": "reliability",
                    "ears": "The OPC-UA client SHALL retry at most once per call on session expiry.",
                    "rationale": "Prevents infinite reconnect loops against misbehaving servers.",
                }
            ],
            "edge_cases": [
                {
                    "id": "EC-1",
                    "trigger": "A newly opened (non-cached) session returns BadSessionIdInvalid.",
                    "expected_behavior": "Surface the error without retrying a second time.",
                    "traces_to": ["FR-2"],
                }
            ],
        },
        "acceptance_criteria": [
            {
                "id": "AC-1",
                "traces_to": ["FR-1", "FR-2"],
                "given": "a cached OPC-UA session whose server has expired it",
                "when": "read_tag is executed and the server returns BadSessionIdInvalid (0x80250000)",
                "then": "the client discards the cached session, establishes a new session, retries once, and returns the tag value",
            },
            {
                "id": "AC-2",
                "traces_to": ["FR-1", "FR-2", "NFR-1"],
                "given": "a cached OPC-UA session that expires during the HITL approval window",
                "when": "the approved write executes and receives BadSessionIdInvalid",
                "then": "the client reconnects once and completes the approved write without losing the approval",
            },
        ],
        "technical_design": {
            "current_behavior": (
                "is_session_level_healthy_error matches the substring 'ServiceFault', classifying "
                "BadSessionIdInvalid as healthy and returning the dead session to the slot."
            ),
            "proposed_design": {
                "summary": (
                    "Check dead session/channel status codes explicitly before falling back to the "
                    "existing healthy-error checks so the existing was_cached reconnect branch runs."
                ),
                "mermaid_diagram": "flowchart LR\n  Call --> Fault[ServiceFault]\n  Fault --> Dead{Dead session code?}\n  Dead -->|Yes| Reconnect[Discard & reconnect once]\n  Dead -->|No| Keep[Keep session]",
            },
            "affected_modules": [
                {
                    "path": "crates/gate-outbound/src/opcua/client.rs",
                    "symbol": "is_session_level_healthy_error",
                    "change_type": "modify",
                    "summary": "Classify dead session/channel status codes as unhealthy before substring matching.",
                    "contract_changes": "None (internal helper behavior fix).",
                }
            ],
            "data_and_migration": "N/A",
            "security_and_rollout": "N/A",
            "decisions": [
                {
                    "id": "DEC-1",
                    "topic": "Reactive status-code check vs. proactive idle-timeout expiry",
                    "chosen": "Reactive check on dead session/channel status codes only",
                    "from_open_decision": True,
                    "rationale": "Minimal, bounded fix reusing the existing was_cached reconnect path without timer drift or extra session churn.",
                    "evidence": [
                        "crates/gate-outbound/src/opcua/client.rs: existing was_cached reconnect-and-retry branch already handles unhealthy sessions.",
                        "Issue #39 audit log confirms server returns status=0x80250000 on ServiceFault.",
                    ],
                    "alternatives": [
                        {
                            "option": "Proactive idle expiry using revised_session_timeout",
                            "rejected_reason": "Adds clock tracking and preemptive reconnects even when servers extend sessions; can be added separately if needed.",
                        },
                        {
                            "option": "Background keep-alive loop",
                            "rejected_reason": "Introduces extra background tasks and polling load against OT devices.",
                        },
                    ],
                }
            ],
            "testing_seams": [
                {
                    "id": "TEST-1",
                    "traces_to": ["AC-1", "AC-2", "EC-1"],
                    "seam": "Mock OPC-UA TCP server in gate-outbound test suite",
                    "test_type": "integration",
                    "description": "Simulate BadSessionIdInvalid on cached session for both read and write and verify single reconnect-and-retry.",
                    "command": "cargo test -p gate-outbound opcua",
                }
            ],
        },
        "tasks": [
            {
                "id": "TASK-1",
                "title": "Classify dead OPC-UA session/channel status codes as unhealthy",
                "traces_to": ["FR-1", "FR-2", "AC-1", "AC-2"],
                "files": ["crates/gate-outbound/src/opcua/client.rs"],
                "verification": "cargo test -p gate-outbound opcua",
                "depends_on": [],
            },
            {
                "id": "TASK-2",
                "title": "Add mock-server regression tests for expired session read and write recovery",
                "traces_to": ["TEST-1", "AC-1", "AC-2", "EC-1"],
                "files": ["crates/gate-outbound/src/opcua/client.rs"],
                "verification": "cargo test -p gate-outbound opcua",
                "depends_on": ["TASK-1"],
            },
        ],
    }


class TestSpecValidation(unittest.TestCase):
    def test_valid_spec_passes(self) -> None:
        spec = rs.normalize_spec_payload(_sample_spec())
        self.assertEqual(rs.validate_spec_payload(spec), [])

    def test_defaults_schema_version_and_branch(self) -> None:
        raw = _sample_spec()
        del raw["schema_version"]
        del raw["branch"]
        normalized = rs.normalize_spec_payload(raw)
        self.assertEqual(normalized["schema_version"], "1.0")
        self.assertEqual(normalized["branch"], "factory/issue-39")
        self.assertEqual(rs.validate_spec_payload(normalized), [])

    def test_rejects_missing_shall_in_ears(self) -> None:
        spec = _sample_spec()
        spec["requirements"]["functional"][0]["ears"] = "Client handles expired sessions."
        errors = rs.validate_spec_payload(spec)
        self.assertTrue(any("SHALL" in e for e in errors))

    def test_rejects_uncovered_fr_and_ac(self) -> None:
        no_ac = _sample_spec()
        no_ac["acceptance_criteria"][0]["traces_to"] = ["FR-1"]
        no_ac["acceptance_criteria"][1]["traces_to"] = ["FR-1"]
        self.assertTrue(
            any("FR-2" in e and "acceptance criterion" in e for e in rs.validate_spec_payload(no_ac))
        )

        no_task = _sample_spec()
        no_task["tasks"][0]["traces_to"] = ["FR-1"]
        no_task["tasks"][1]["traces_to"] = ["EC-1"]
        self.assertTrue(
            any("FR-2" in e and "task" in e for e in rs.validate_spec_payload(no_task))
        )

        no_test = _sample_spec()
        no_test["technical_design"]["testing_seams"][0]["traces_to"] = ["AC-1"]
        self.assertTrue(
            any("AC-2" in e and "testing seam" in e for e in rs.validate_spec_payload(no_test))
        )

    def test_rejects_unknown_trace_id(self) -> None:
        spec = _sample_spec()
        spec["acceptance_criteria"][0]["traces_to"].append("FR-99")
        errors = rs.validate_spec_payload(spec)
        self.assertTrue(any("FR-99" in e for e in errors))

    def test_rejects_task_dependency_cycle(self) -> None:
        spec = _sample_spec()
        spec["tasks"][0]["depends_on"] = ["TASK-2"]
        spec["tasks"][1]["depends_on"] = ["TASK-1"]
        errors = rs.validate_spec_payload(spec)
        self.assertTrue(any("cycle" in e.lower() for e in errors))

    def test_rejects_decision_without_evidence_or_alternatives(self) -> None:
        no_ev = _sample_spec()
        no_ev["technical_design"]["decisions"][0]["evidence"] = []
        self.assertTrue(
            any("evidence" in e for e in rs.validate_spec_payload(no_ev))
        )

        no_alt = _sample_spec()
        no_alt["technical_design"]["decisions"][0]["alternatives"] = []
        self.assertTrue(
            any("alternatives" in e for e in rs.validate_spec_payload(no_alt))
        )

    def test_rejects_empty_non_goals(self) -> None:
        spec = _sample_spec()
        spec["non_goals"] = []
        self.assertTrue(any("non_goals" in e for e in rs.validate_spec_payload(spec)))

    def test_adaptive_bug_with_null_mermaid_and_na_sections(self) -> None:
        spec = _sample_spec()
        spec["technical_design"]["proposed_design"]["mermaid_diagram"] = None
        spec["technical_design"]["data_and_migration"] = "N/A"
        spec["technical_design"]["security_and_rollout"] = "N/A"
        self.assertEqual(rs.validate_spec_payload(spec), [])
        md = rs.render_pr_body(spec)
        self.assertNotIn("```mermaid", md)
        self.assertIn("### Data & Migration\n\nN/A", md)


class TestSpecRenderingAndCli(unittest.TestCase):
    def test_decisions_and_evidence_are_visible_outside_details(self) -> None:
        md = rs.render_pr_body(_sample_spec())
        details_pos = md.index("<details>")
        dec_pos = md.index("## Decisions & Evidence")
        self.assertLess(dec_pos, details_pos)
        top_section = md[:details_pos]
        self.assertIn("Closes #39", top_section)
        self.assertIn("DEC-1", top_section)
        self.assertIn("**Evidence:**", top_section)
        self.assertIn("status=0x80250000", top_section)
        self.assertIn("**Alternatives Rejected:**", top_section)
        self.assertIn("## Implementation Tasks", top_section)
        self.assertIn("<summary>Technical Design", md)
        self.assertIn("```mermaid", md)
        self.assertIn("<summary>Verification & Testing Seams</summary>", md)
        self.assertIn("<summary>Machine Spec (JSON — spec-39.json)</summary>", md)

    def test_65kb_pr_body_guard_omits_embedded_json(self) -> None:
        spec = _sample_spec()
        md = rs.render_pr_body(spec, embed_json=True, max_body_chars=500)
        self.assertIn("Embedded JSON omitted", md)
        self.assertIn(".factory/runs/spec-39.json", md)
        self.assertNotIn('"schema_version": "1.0"', md)
        self.assertNotIn('"schema_version":"1.0"', md)

    def test_embedded_json_is_minified_and_round_trips_while_spec_out_is_pretty(self) -> None:
        spec = rs.normalize_spec_payload(_sample_spec())
        md = rs.render_pr_body(spec, embed_json=True)
        pretty = json.dumps(spec, indent=2, ensure_ascii=False)
        compact = json.dumps(spec, separators=(",", ":"), ensure_ascii=False)
        self.assertLess(len(compact), len(pretty))
        self.assertIn(f"```json\n{compact}\n```", md)

        pw_path = pathlib.Path(__file__).resolve().parents[1] / "skills" / "builder" / "scripts" / "prepare_worktree.py"
        pw_spec = importlib.util.spec_from_file_location("builder_prepare_worktree_rt", pw_path)
        assert pw_spec and pw_spec.loader
        pw_mod = importlib.util.module_from_spec(pw_spec)
        sys.modules["builder_prepare_worktree_rt"] = pw_mod
        pw_spec.loader.exec_module(pw_mod)
        extracted = pw_mod.extract_spec_from_pr_body(md)
        self.assertEqual(extracted, spec)

        with tempfile.TemporaryDirectory() as tmp:
            spec_out = pathlib.Path(tmp) / "spec-39.json"
            body_out = pathlib.Path(tmp) / "pr-body-39.md"
            res = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "--spec-out",
                    str(spec_out),
                    "--pr-body-out",
                    str(body_out),
                    "--validate-only",
                ],
                input=json.dumps(spec),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn('\n  "schema_version": "1.0"', spec_out.read_text(encoding="utf-8"))
            self.assertIn(compact, body_out.read_text(encoding="utf-8"))

    def test_cli_outputs_files_and_validates(self) -> None:
        raw = json.dumps(_sample_spec())
        with tempfile.TemporaryDirectory() as tmp:
            spec_out = pathlib.Path(tmp) / ".factory" / "runs" / "spec-39.json"
            body_out = pathlib.Path(tmp) / ".factory" / "runs" / "pr-body-39.md"
            res = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "--spec-out",
                    str(spec_out),
                    "--pr-body-out",
                    str(body_out),
                    "--validate-only",
                ],
                input=raw,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "OK")
            self.assertTrue(spec_out.is_file())
            self.assertTrue(body_out.is_file())
            self.assertEqual(json.loads(spec_out.read_text(encoding="utf-8"))["number"], 39)
            self.assertIn("Closes #39", body_out.read_text(encoding="utf-8"))

        bad = copy.deepcopy(_sample_spec())
        bad["non_goals"] = []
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
        self.assertEqual(rs.validate_spec_payload(ex_payload), [])

        bad = copy.deepcopy(ex_payload)
        bad["requirements"]["functional"][0]["ears"] = "The server returns 200."
        errs = rs.validate_spec_payload(bad)
        self.assertTrue(any("Hint:" in e for e in errs))

    def test_tdd_mode_default_validation_and_rendering(self) -> None:
        raw = _sample_spec()
        raw["tasks"][0].pop("tdd_mode", None)
        norm = rs.normalize_spec_payload(raw)
        self.assertEqual(norm["tasks"][0]["tdd_mode"], "strict")
        self.assertEqual(rs.validate_spec_payload(norm), [])
        md = rs.render_pr_body(norm, embed_json=False)
        self.assertIn("tdd: `strict`", md)

        for mode in ("verify_after", "none"):
            s = copy.deepcopy(norm)
            s["tasks"][0]["tdd_mode"] = mode
            self.assertEqual(rs.validate_spec_payload(s), [])
            self.assertIn(f"tdd: `{mode}`", rs.render_pr_body(s, embed_json=False))

        bad = copy.deepcopy(norm)
        bad["tasks"][0]["tdd_mode"] = "yolo"
        errs = rs.validate_spec_payload(bad)
        self.assertTrue(any("tdd_mode" in e and "Hint:" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
