from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
APPROVER_SCRIPTS = REPO_ROOT / "skills" / "approver" / "scripts"


def _load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ev = _load_module("approver_evaluate_gate", APPROVER_SCRIPTS / "evaluate_gate.py")
up = _load_module("approver_upload_evidence", APPROVER_SCRIPTS / "upload_evidence.py")
pub = _load_module("approver_publish_approval", APPROVER_SCRIPTS / "publish_approval.py")


def _git(cwd: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)


def _pass_verdict(reviewer: str) -> dict:
    return {
        "schema_version": "1.0",
        "reviewer": reviewer,
        "status": "pass",
        "summary": f"{reviewer} passed with zero blockers.",
        "checked_files": ["src/app.py"],
        "findings": [],
    }


def _ready_report(changed_files: list[str] | None = None) -> dict:
    return {
        "schema_version": "1.0",
        "worker_type": "builder",
        "status": "ready_for_approval",
        "repository": "acme/demo",
        "number": 42,
        "issue_number": "#42",
        "pr_number": 108,
        "pr_url": "https://github.com/acme/demo/pull/108",
        "branch": "factory/issue-42",
        "base_branch": "main",
        "head_commit": "abc1234",
        "spec_path": ".factory/runs/spec-42.json",
        "changed_files": changed_files if changed_files is not None else ["src/app.py"],
        "tasks": [
            {
                "id": "TASK-1",
                "title": "Add status banner",
                "status": "completed",
                "commit": "abc1234",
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
            "summary": "All checks passed.",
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


def _config(
    *,
    auto_merge_enabled: bool = True,
    asset_host: str = "orphan_branch",
    preview_command: str | None = "npm run preview",
    require_human_globs: list[str] | None = None,
) -> dict:
    return {
        "schema_version": "1.0",
        "project": {"name": "demo", "stacks": ["node"], "default_branch": "main", "conventions": []},
        "issue_tracker": {"default_label": "factory", "needs_info_label": "needs-info"},
        "checks": {"script": ".factory/check.sh", "fast_steps": ["lint"], "full_steps": ["test"], "ci_only_skipped": []},
        "reviews": {
            "always": ["code", "security"],
            "conditional": [
                {"reviewer": "ui", "globs": ["web/assets/**", "**/*.css", "**/*.html"]},
                {"reviewer": "ux", "globs": ["web/assets/**", "**/*.html"]},
            ],
        },
        "builder": {"max_check_retries": 3, "max_review_cycles": 2},
        "evidence": {
            "asset_host": asset_host,
            "asset_branch": "factory-assets",
            "preview_command": preview_command,
        },
        "approver": {
            "auto_merge_enabled": auto_merge_enabled,
            "merge_method": "squash",
            "require_human_globs": require_human_globs if require_human_globs is not None else [".github/workflows/**", "src/auth/**"],
        },
    }


class EvaluateGateTests(unittest.TestCase):
    def test_rejects_blocked_report(self) -> None:
        blocked = _ready_report()
        blocked["status"] = "blocked"
        blocked["escalation"] = {
            "reason": "check_retries_exhausted",
            "summary": "Failed",
            "failed_stage": "check:full",
            "blocking_items": ["unit test failed"],
            "suggested_human_action": "Fix failing test",
            "wip_pushed": True,
        }
        with self.assertRaises(ValueError):
            ev.evaluate_gate(blocked, _config(), capture_tools_detector=lambda _r: [])

    def test_auto_merge_when_low_risk_and_enabled(self) -> None:
        report = _ready_report(["src/app.py"])
        gate = ev.evaluate_gate(report, _config(auto_merge_enabled=True), capture_tools_detector=lambda _r: [])
        self.assertEqual(gate["gate"], "auto_merge")
        self.assertEqual(gate["matched_human_globs"], [])
        self.assertEqual(gate["evidence_plan"]["mode"], "transcript_only")
        self.assertFalse(gate["evidence_plan"]["blocking"])
        self.assertIsInstance(gate["evidence_plan"]["visual_capture_paths"], dict)

    def test_human_review_on_high_risk_glob_and_disabled_auto_merge(self) -> None:
        report = _ready_report(["src/auth/login.py"])
        gate = ev.evaluate_gate(report, _config(auto_merge_enabled=True), capture_tools_detector=lambda _r: [])
        self.assertEqual(gate["gate"], "human_review")
        self.assertEqual(gate["human_review_label"], "needs-human-review")
        self.assertEqual(gate["matched_human_globs"][0]["glob"], "src/auth/**")

        gate2 = ev.evaluate_gate(_ready_report(["src/app.py"]), _config(auto_merge_enabled=False), capture_tools_detector=lambda _r: [])
        self.assertEqual(gate2["gate"], "human_review")

    def test_evidence_plan_3_tier_modes(self) -> None:
        ui_report = _ready_report(["web/assets/index.html"])
        # Capture tool present + preview_command -> before_and_after_visual
        g_visual = ev.evaluate_gate(ui_report, _config(), capture_tools_detector=lambda _r: ["playwright"])
        self.assertEqual(g_visual["evidence_plan"]["mode"], "before_and_after_visual")
        self.assertFalse(g_visual["evidence_plan"]["blocking"])

        # No capture tool installed -> non-blocking graceful transcript fallback
        g_fallback = ev.evaluate_gate(ui_report, _config(), capture_tools_detector=lambda _r: [])
        self.assertEqual(g_fallback["evidence_plan"]["mode"], "transcript_fallback_no_capture_tool")
        self.assertFalse(g_fallback["evidence_plan"]["blocking"])

        # asset_host=none -> transcript_only
        g_none = ev.evaluate_gate(ui_report, _config(asset_host="none"), capture_tools_detector=lambda _r: ["playwright"])
        self.assertEqual(g_none["evidence_plan"]["mode"], "transcript_only")

    def test_splits_missing_local_tools_into_gaps_and_newly_available(self) -> None:
        cfg = _config(auto_merge_enabled=True)
        cfg["checks"]["missing_local_tools"] = [
            {
                "tool": "cargo-mutants",
                "ci_job": "mutants-diff",
                "install_hint": "cargo install cargo-mutants",
            },
            {
                "tool": "diff-cover",
                "ci_job": "coverage-diff",
                "install_hint": "pip install diff-cover",
            },
        ]
        gate = ev.evaluate_gate(
            _ready_report(["src/app.py"]),
            cfg,
            capture_tools_detector=lambda _r: [],
            tool_checker=lambda tool, _r: tool == "diff-cover",
        )
        self.assertEqual([g["tool"] for g in gate["local_tool_gaps"]], ["cargo-mutants"])
        self.assertEqual([t["tool"] for t in gate["newly_available_tools"]], ["diff-cover"])


class UploadEvidenceTests(unittest.TestCase):
    def test_none_mode_skips_upload(self) -> None:
        res = up.upload_evidence(_config(asset_host="none"), pr_number=10, asset_specs=[])
        self.assertTrue(res["skipped"])
        self.assertEqual(res["assets"], [])

    def test_orphan_branch_creates_and_appends_without_disturbing_main(self) -> None:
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
            (repo / "README.md").write_text("clean\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")
            _git(repo, "push", "-u", "origin", "main")

            # Dirty main checkout to prove isolation
            (repo / "README.md").write_text("dirty user edit\n", encoding="utf-8")

            img1 = tmp / "before-main.png"
            img2 = tmp / "after-main.png"
            img1.write_bytes(b"PNG-BEFORE")
            img2.write_bytes(b"PNG-AFTER")

            res1 = up.upload_evidence(
                _config(asset_host="orphan_branch"),
                repo_dir=str(repo),
                repo="acme/demo",
                pr_number=108,
                commit_sha="abc1234",
                asset_specs=[f"before-main={img1}"],
            )
            self.assertTrue(res1["pushed"])
            self.assertEqual(
                res1["assets"][0]["url"],
                "https://github.com/acme/demo/blob/factory-assets/pr-108/abc1234/before-main.png?raw=true",
            )

            # Second upload appends to existing orphan branch
            res2 = up.upload_evidence(
                _config(asset_host="orphan_branch"),
                repo_dir=str(repo),
                repo="acme/demo",
                pr_number=108,
                commit_sha="abc1234",
                asset_specs=[f"after-main={img2}"],
            )
            self.assertTrue(res2["pushed"])

            # Verify both files exist on origin's factory-assets branch
            tree = subprocess.run(
                ["git", "-C", str(origin), "ls-tree", "-r", "--name-only", "factory-assets"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.splitlines()
            self.assertIn("pr-108/abc1234/before-main.png", tree)
            self.assertIn("pr-108/abc1234/after-main.png", tree)

            # Main checkout remained untouched
            self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "dirty user edit\n")
            self.assertEqual(_git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "main")


class PublishApprovalTests(unittest.TestCase):
    def test_render_comment_before_after_table_and_traceability(self) -> None:
        report = _ready_report(["web/assets/index.html"])
        gate = ev.evaluate_gate(report, _config(auto_merge_enabled=True), capture_tools_detector=lambda _r: ["playwright"])
        evidence = {
            "assets": [
                {"label": "before-home", "url": "https://example.com/before.png"},
                {"label": "after-home", "url": "https://example.com/after.png"},
            ],
            "transcript": "All 12 tests passed.",
        }
        spec = {
            "requirements": {"functional": [{"id": "FR-1", "ears": "The UI SHALL display status."}]},
            "acceptance_criteria": [{"id": "AC-1", "given": "Loaded", "when": "Opened", "then": "Banner shows"}],
        }
        md = pub.render_approval_comment(report, gate, spec=spec, evidence=evidence)
        self.assertIn(pub.APPROVER_MARKER, md)
        self.assertIn("Auto-Merge Armed (`squash`)", md)
        self.assertIn("| View | Before | After |", md)
        self.assertIn("![before-home](https://example.com/before.png)", md)
        self.assertIn("![after-home](https://example.com/after.png)", md)
        self.assertIn("All 12 tests passed.", md)
        self.assertIn("FR-1", md)
        self.assertIn("AC-1", md)
        self.assertIn("exited immediately without polling", md)
        self.assertIn("### Checks & Reviews", md)

        report_combined = _ready_report(["web/assets/index.html"])
        report_combined["extensions"] = {"review_mode": "combined"}
        self.assertIn("### Checks & Combined Reviews", pub.render_approval_comment(report_combined, gate))

        report_parallel = _ready_report(["web/assets/index.html"])
        report_parallel["extensions"] = {"review_mode": "parallel"}
        self.assertIn("### Checks & Parallel Reviews", pub.render_approval_comment(report_parallel, gate))

    def test_publish_auto_merge_and_worktree_cleanup_mocked(self) -> None:
        report = _ready_report(["src/app.py"])
        gate = ev.evaluate_gate(report, _config(auto_merge_enabled=True), capture_tools_detector=lambda _r: [])
        calls: list[list[str]] = []

        def fake_runner(args: list[str], _stdin: str | None) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            wt = root / ".factory" / "runs" / "worktrees" / "issue-42"
            wt.mkdir(parents=True)
            res = pub.publish_approval(report, gate, repo_dir=str(root), cmd_runner=fake_runner)

        self.assertTrue(res["comment_posted"])
        self.assertTrue(res["marked_ready"])
        self.assertTrue(res["auto_merge_armed"])
        self.assertFalse(res["label_applied"])
        self.assertTrue(res["worktree_cleaned"])
        self.assertEqual(calls[0][:3], ["gh", "pr", "comment"])
        self.assertEqual(calls[1][:3], ["gh", "pr", "ready"])
        self.assertEqual(calls[2][:3], ["gh", "pr", "merge"])
        self.assertIn("--auto", calls[2])
        self.assertIn("--squash", calls[2])
        self.assertIn("--delete-branch", calls[2])

    def test_publish_human_review_labels_and_auto_merge_rejection_fallback(self) -> None:
        report = _ready_report(["src/auth/login.py"])
        gate = ev.evaluate_gate(report, _config(auto_merge_enabled=True), capture_tools_detector=lambda _r: [])
        calls: list[list[str]] = []

        def ok_runner(args: list[str], _stdin: str | None) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        res = pub.publish_approval(report, gate, keep_worktree=True, cmd_runner=ok_runner)
        self.assertEqual(res["gate"], "human_review")
        self.assertTrue(res["label_applied"])
        self.assertFalse(res["auto_merge_armed"])
        self.assertFalse(res["worktree_cleaned"])
        self.assertTrue(any(c[:3] == ["gh", "pr", "edit"] and "needs-human-review" in c for c in calls))

        # Now verify --auto rejection falls back to needs-human-review
        low_gate = ev.evaluate_gate(_ready_report(["src/app.py"]), _config(auto_merge_enabled=True), capture_tools_detector=lambda _r: [])

        def reject_auto(args: list[str], _stdin: str | None) -> subprocess.CompletedProcess[str]:
            if args[:3] == ["gh", "pr", "merge"]:
                return subprocess.CompletedProcess(args, 1, "", "auto-merge is not allowed for this repository")
            return subprocess.CompletedProcess(args, 0, "", "")

        fb = pub.publish_approval(_ready_report(["src/app.py"]), low_gate, keep_worktree=True, cmd_runner=reject_auto)
        self.assertFalse(fb["auto_merge_armed"])
        self.assertTrue(fb["auto_merge_fallback"])
        self.assertTrue(fb["label_applied"])

    def test_publish_renders_local_tool_gaps_note_and_returns_lists(self) -> None:
        cfg = _config(auto_merge_enabled=True)
        cfg["checks"]["missing_local_tools"] = [
            {
                "tool": "cargo-mutants",
                "ci_job": "mutants-diff",
                "install_hint": "cargo install cargo-mutants",
            }
        ]
        report = _ready_report(["src/app.py"])
        gate = ev.evaluate_gate(
            report,
            cfg,
            capture_tools_detector=lambda _r: [],
            tool_checker=lambda _tool, _r: False,
        )
        res = pub.publish_approval(report, gate, dry_run=True)
        self.assertEqual([g["tool"] for g in res["local_tool_gaps"]], ["cargo-mutants"])
        self.assertEqual(res["newly_available_tools"], [])
        self.assertIn("Local check gaps", res["comment_body"])
        self.assertIn("mutants-diff", res["comment_body"])
        self.assertIn("cargo install cargo-mutants", res["comment_body"])


if __name__ == "__main__":
    unittest.main()
