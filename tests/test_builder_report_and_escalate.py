from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
VALIDATOR_PATH = REPO_ROOT / "skills" / "builder" / "scripts" / "validate_build_report.py"
ESCALATE_PATH = REPO_ROOT / "skills" / "builder" / "scripts" / "escalate_pr.py"


def _load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


vr = _load_module("builder_validate_build_report", VALIDATOR_PATH)
esc = _load_module("builder_escalate_pr", ESCALATE_PATH)


def _git(cwd: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)


def _pass_verdict(reviewer: str) -> dict:
    return {
        "schema_version": "1.0",
        "reviewer": reviewer,
        "status": "pass",
        "summary": f"{reviewer} review passed with zero blockers.",
        "checked_files": ["src/health.py"],
        "findings": [
            {
                "id": f"{reviewer.upper()}-1",
                "severity": "nit",
                "title": "Minor naming polish",
                "file": "src/health.py",
                "line": 12,
                "spec_refs": ["FR-1"],
                "evidence": "Line 12 uses generic name `res`.",
                "suggested_fix": "Rename `res` to `payload`.",
            }
        ],
    }


def _blocked_verdict(reviewer: str = "security") -> dict:
    return {
        "schema_version": "1.0",
        "reviewer": reviewer,
        "status": "changes_requested",
        "summary": "Found one blocking vulnerability.",
        "checked_files": ["src/health.py"],
        "findings": [
            {
                "id": "SEC-1",
                "severity": "blocker",
                "title": "Avoid shell=True",
                "file": "src/health.py",
                "line": 20,
                "spec_refs": ["NFR-1"],
                "evidence": "Calls subprocess.run(..., shell=True) with untrusted arg.",
                "suggested_fix": "Pass argv list without shell=True.",
            }
        ],
    }


def _ready_report() -> dict:
    return {
        "schema_version": "1.0",
        "worker_type": "builder",
        "status": "ready_for_approval",
        "repository": "acme/demo",
        "number": 40,
        "issue_number": "#40",
        "pr_number": 77,
        "pr_url": "https://github.com/acme/demo/pull/77",
        "branch": "factory/issue-40",
        "base_branch": "main",
        "head_commit": "deadbeef",
        "spec_path": ".factory/runs/spec-40.json",
        "changed_files": ["src/health.py", "tests/test_health.py"],
        "tasks": [
            {
                "id": "TASK-1",
                "title": "Add health helper",
                "status": "completed",
                "commit": "deadbeef",
                "tdd_verified": True,
                "verification_command": "python3 -m unittest",
            }
        ],
        "checks": {
            "script": ".factory/check.sh",
            "fast_attempts": 1,
            "full_attempts": 1,
            "max_check_retries": 3,
            "last_full_passed": True,
            "summary": "All fast and full checks passed.",
        },
        "reviews": {
            "cycles_run": 1,
            "max_review_cycles": 2,
            "selected": ["code", "security"],
            "skipped": ["ui", "ux"],
            "verdicts": [_pass_verdict("code"), _pass_verdict("security")],
            "unresolved_blockers": 0,
        },
        "escalation": None,
    }


def _blocked_report() -> dict:
    report = _ready_report()
    report["status"] = "blocked"
    report["tasks"].append(
        {
            "id": "TASK-2",
            "title": "Wire /health route",
            "status": "failed",
            "commit": None,
            "tdd_verified": False,
            "verification_command": "python3 -m unittest",
        }
    )
    report["checks"]["full_attempts"] = 3
    report["checks"]["last_full_passed"] = False
    report["reviews"]["verdicts"] = [_pass_verdict("code"), _blocked_verdict("security")]
    report["reviews"]["unresolved_blockers"] = 1
    report["escalation"] = {
        "reason": "review_cycles_exhausted",
        "summary": "Security blocker remained after 2 review cycles.",
        "failed_stage": "review:security",
        "blocking_items": ["SEC-1: Avoid shell=True in src/health.py:20"],
        "suggested_human_action": "Review src/health.py:20 and switch subprocess call to argv list.",
        "wip_pushed": False,
    }
    return report


class BuildReportAndEscalateTests(unittest.TestCase):
    def test_validate_review_verdict_enforces_status_blocker_invariant(self) -> None:
        self.assertEqual(vr.validate_review_verdict(_pass_verdict("code")), [])
        self.assertEqual(vr.validate_review_verdict(_blocked_verdict("security")), [])

        bad_pass = _blocked_verdict("security")
        bad_pass["status"] = "pass"
        errs = vr.validate_review_verdict(bad_pass)
        self.assertTrue(any("blocker" in e for e in errs))

        bad_changes = _pass_verdict("code")
        bad_changes["status"] = "changes_requested"
        errs2 = vr.validate_review_verdict(bad_changes)
        self.assertTrue(any("zero 'blocker'" in e for e in errs2))

    def test_validate_ready_and_blocked_build_reports(self) -> None:
        ready = _ready_report()
        self.assertEqual(vr.validate_build_report(ready), [])
        md = vr.render_build_report_markdown(ready)
        self.assertIn("## Build Report — #40 (Ready for Approval)", md)
        self.assertIn("`TASK-1`", md)

        blocked = _blocked_report()
        self.assertEqual(vr.validate_build_report(blocked), [])
        md_blocked = vr.render_build_report_markdown(blocked)
        self.assertIn("## Build Report — #40 (Blocked)", md_blocked)
        self.assertIn("review_cycles_exhausted", md_blocked)

    def test_ready_report_rejects_unresolved_blocker_or_missing_verdict(self) -> None:
        bad = _ready_report()
        bad["reviews"]["verdicts"] = [_pass_verdict("code")]
        errs = vr.validate_build_report(bad)
        self.assertTrue(any("Missing verdict" in e for e in errs))

        bad2 = _ready_report()
        bad2["reviews"]["verdicts"] = [_pass_verdict("code"), _blocked_verdict("security")]
        bad2["reviews"]["unresolved_blockers"] = 1
        errs2 = vr.validate_build_report(bad2)
        self.assertTrue(any("status 'pass'" in e for e in errs2))

    def test_merge_review_verdicts_recomputes_blocker_count(self) -> None:
        report = _ready_report()
        report["reviews"]["verdicts"] = [_pass_verdict("code")]
        merged = vr.merge_review_verdicts(report, [_blocked_verdict("security")])
        self.assertEqual(merged["reviews"]["unresolved_blockers"], 1)
        self.assertEqual(len(merged["reviews"]["verdicts"]), 2)

    def test_escalate_pr_commits_wip_pushes_and_renders_dry_run_comment(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = pathlib.Path(tmpdir)
            origin = tmp / "origin.git"
            repo = tmp / "repo"
            origin.mkdir()
            repo.mkdir()
            subprocess.run(["git", "init", "--bare", str(origin)], capture_output=True, text=True, check=True)
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.name", "Test Bot")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "remote", "add", "origin", str(origin))
            (repo / "README.md").write_text("demo\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")
            _git(repo, "push", "-u", "origin", "main")

            _git(repo, "checkout", "-b", "factory/issue-40")
            (repo / "wip.txt").write_text("partial work\n", encoding="utf-8")

            report_path = tmp / "build-report-40.json"
            report_path.write_text(json.dumps(_blocked_report(), indent=2) + "\n", encoding="utf-8")

            res = esc.escalate_pr(
                report_path=str(report_path),
                worktree_dir=str(repo),
                commit_wip=True,
                dry_run=True,
            )
            self.assertTrue(res["wip_committed"])
            self.assertTrue(res["pushed"])
            self.assertFalse(res["comment_posted"])
            self.assertTrue(res["dry_run"])
            self.assertIn(esc.ESCALATION_MARKER, res["comment_body"])
            self.assertIn("review_cycles_exhausted", res["comment_body"])
            self.assertIn("SEC-1: Avoid shell=True", res["comment_body"])

            # Verify commit reached bare origin
            remote_log = subprocess.run(
                ["git", "-C", str(origin), "log", "factory/issue-40", "-n", "1", "--format=%s"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(remote_log.stdout.strip(), "wip(#40): blocked - review cycles exhausted")

            # Verify build report on disk updated head_commit to the new WIP SHA
            updated_report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(updated_report["head_commit"], res["head_commit"])
            self.assertTrue(updated_report["escalation"]["wip_pushed"])
            self.assertIsNone(res["comment_url"])

            # Verify comment_url extraction from mocked gh pr comment stdout
            orig_run = subprocess.run

            def fake_run(cmd, *args, **kwargs):
                if isinstance(cmd, list) and cmd[:3] == ["gh", "pr", "comment"]:
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        "https://github.com/acme/demo/pull/99#issuecomment-12345\n",
                        "",
                    )
                return orig_run(cmd, *args, **kwargs)

            with unittest.mock.patch.object(esc.subprocess, "run", side_effect=fake_run):
                live_res = esc.escalate_pr(
                    report_path=str(report_path),
                    worktree_dir=str(repo),
                    pr_number=99,
                    skip_push=True,
                    dry_run=False,
                )
            self.assertTrue(live_res["comment_posted"])
            self.assertEqual(
                live_res["comment_url"],
                "https://github.com/acme/demo/pull/99#issuecomment-12345",
            )

    def test_escalate_pr_rejects_non_blocked_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = pathlib.Path(tmpdir)
            report_path = tmp / "ready.json"
            report_path.write_text(json.dumps(_ready_report()), encoding="utf-8")
            with self.assertRaises(ValueError):
                esc.escalate_pr(
                    report_path=str(report_path),
                    worktree_dir=str(tmp),
                    skip_push=True,
                    dry_run=True,
                )

    def test_example_flags_and_actionable_hints(self) -> None:
        ex_rev = subprocess.run(
            [sys.executable, str(VALIDATOR_PATH), "validate-review", "--example"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ex_rev.returncode, 0, ex_rev.stderr)
        self.assertEqual(vr.validate_review_verdict(json.loads(ex_rev.stdout)), [])

        ex_rep = subprocess.run(
            [sys.executable, str(VALIDATOR_PATH), "build-report", "--example"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ex_rep.returncode, 0, ex_rep.stderr)
        self.assertEqual(vr.validate_build_report(json.loads(ex_rep.stdout)), [])

        bad_pass = _blocked_verdict("security")
        bad_pass["status"] = "pass"
        errs = vr.validate_review_verdict(bad_pass)
        self.assertTrue(any("Hint:" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
