"""Unit tests for skills/spec-writer/scripts/publish_draft_pr.py."""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

SCRIPT_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "skills"
    / "spec-writer"
    / "scripts"
    / "publish_draft_pr.py"
)
SPEC = importlib.util.spec_from_file_location("publish_draft_pr", SCRIPT_PATH)
assert SPEC and SPEC.loader
pub = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pub)


def _git(args: list[str], cwd: pathlib.Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )


class TestWorktreeIsolation(unittest.TestCase):
    def test_empty_anchor_commit_does_not_disturb_dirty_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            bare = root / "origin.git"
            clone = root / "work"
            bare.mkdir()

            _git(["init", "--bare", "-b", "main"], bare)
            _git(["clone", str(bare), str(clone)], root)
            _git(["config", "user.name", "Test User"], clone)
            _git(["config", "user.email", "test@example.com"], clone)

            (clone / "README.md").write_text("initial\n", encoding="utf-8")
            _git(["add", "README.md"], clone)
            _git(["commit", "-m", "initial commit"], clone)
            _git(["push", "-u", "origin", "main"], clone)

            # Switch to a feature branch with uncommitted dirty work.
            _git(["checkout", "-b", "wip/my-work"], clone)
            dirty_file = clone / "dirty.txt"
            dirty_file.write_text("keep me safe\n", encoding="utf-8")

            info = pub.create_branch_with_empty_commit_via_worktree(
                str(clone),
                "factory/issue-39",
                "main",
                39,
                push=True,
                fetch=True,
            )
            self.assertEqual(info["branch"], "factory/issue-39")
            self.assertTrue(info["pushed"])
            self.assertTrue(info["commit"])

            # Local checkout and dirty file are untouched.
            branch_now = _git(["rev-parse", "--abbrev-ref", "HEAD"], clone).stdout.strip()
            self.assertEqual(branch_now, "wip/my-work")
            self.assertEqual(dirty_file.read_text(encoding="utf-8"), "keep me safe\n")

            # Temp worktree was cleaned up.
            wt_list = _git(["worktree", "list"], clone).stdout.strip().splitlines()
            self.assertEqual(len(wt_list), 1)

            # Origin bare repo has the new branch with empty anchor commit.
            remote_msg = _git(["log", "-1", "--pretty=%s", "factory/issue-39"], bare).stdout.strip()
            self.assertEqual(remote_msg, "chore(factory): draft spec for #39")
            diff_stat = _git(["diff", "--stat", "main..factory/issue-39"], bare).stdout.strip()
            self.assertEqual(diff_stat, "")


class TestInspectAndPublish(unittest.TestCase):
    def test_find_open_pr_with_review_feedback(self) -> None:
        def fake_runner(query: str, variables: dict) -> dict:
            return {
                "data": {
                    "repository": {
                        "pullRequests": {
                            "nodes": [
                                {
                                    "number": 77,
                                    "title": "spec(#39): Fix session expiry",
                                    "url": "https://github.com/acme/demo/pull/77",
                                    "isDraft": True,
                                    "baseRefName": "main",
                                    "headRefName": "factory/issue-39",
                                    "body": "Closes #39",
                                    "comments": {
                                        "nodes": [
                                            {
                                                "author": {"login": "reviewer"},
                                                "createdAt": "2026-12-28T10:00:00Z",
                                                "url": "https://github.com/acme/demo/pull/77#c1",
                                                "body": "Please add EC-2.",
                                            }
                                        ]
                                    },
                                    "reviews": {
                                        "nodes": [
                                            {
                                                "author": {"login": "reviewer"},
                                                "state": "CHANGES_REQUESTED",
                                                "submittedAt": "2026-12-28T11:00:00Z",
                                                "body": "Clarify retry count.",
                                                "comments": {"nodes": []},
                                            }
                                        ]
                                    },
                                }
                            ]
                        }
                    }
                }
            }

        pr = pub.find_open_pr("acme/demo", "factory/issue-39", graphql_runner=fake_runner)
        assert pr is not None
        self.assertEqual(pr["number"], 77)
        self.assertTrue(pr["is_draft"])
        self.assertEqual(len(pr["comments"]), 1)
        self.assertEqual(len(pr["reviews"]), 1)

        none_pr = pub.find_open_pr(
            "acme/demo",
            "factory/issue-40",
            graphql_runner=lambda q, v: {"data": {"repository": {"pullRequests": {"nodes": []}}}},
        )
        self.assertIsNone(none_pr)

    def test_publish_updates_existing_pr_in_place(self) -> None:
        existing = {
            "number": 77,
            "title": "spec(#39): Old",
            "url": "https://github.com/acme/demo/pull/77",
            "is_draft": True,
        }
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            body_file = pathlib.Path(tmp) / "pr.md"
            body_file.write_text("Closes #39\n", encoding="utf-8")

            with (
                mock.patch.object(pub, "find_open_pr", return_value=existing),
                mock.patch.object(pub, "create_branch_with_empty_commit_via_worktree") as wt_mock,
                mock.patch.object(pub.subprocess, "run", side_effect=fake_run),
            ):
                rc = pub.main(
                    [
                        "publish",
                        "--repo",
                        "acme/demo",
                        "--issue",
                        "39",
                        "--title",
                        "spec(#39): Revised",
                        "--body-file",
                        str(body_file),
                    ]
                )
            self.assertEqual(rc, 0)
            wt_mock.assert_not_called()
            self.assertEqual(calls[0][:4], ["gh", "pr", "edit", "77"])

    def test_publish_creates_draft_pr_and_applies_label(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[:3] == ["gh", "pr", "create"]:
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=0,
                    stdout="https://github.com/acme/demo/pull/88\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            body_file = pathlib.Path(tmp) / "pr.md"
            body_file.write_text("Closes #39\n", encoding="utf-8")

            with (
                mock.patch.object(pub, "find_open_pr", return_value=None),
                mock.patch.object(pub, "detect_base_branch", return_value="main"),
                mock.patch.object(
                    pub,
                    "create_branch_with_empty_commit_via_worktree",
                    return_value={"branch": "factory/issue-39", "base": "main", "commit": "abc1234", "pushed": True},
                ) as wt_mock,
                mock.patch.object(pub.subprocess, "run", side_effect=fake_run),
            ):
                rc = pub.main(
                    [
                        "publish",
                        "--repo",
                        "acme/demo",
                        "--issue",
                        "39",
                        "--title",
                        "spec(#39): Fix session expiry",
                        "--body-file",
                        str(body_file),
                        "--label",
                        "spec-review",
                    ]
                )
            self.assertEqual(rc, 0)
            wt_mock.assert_called_once()
            self.assertEqual(calls[0][:4], ["gh", "pr", "create", "--draft"])
            self.assertEqual(calls[1][:3], ["gh", "label", "create"])
            self.assertEqual(calls[2][:3], ["gh", "pr", "edit"])
            self.assertIn("--add-label", calls[2])

    def test_publish_dry_run_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            body_file = pathlib.Path(tmp) / "pr.md"
            body_file.write_text("Closes #39\n", encoding="utf-8")

            with (
                mock.patch.object(pub, "find_open_pr", return_value=None),
                mock.patch.object(pub, "detect_base_branch", return_value="main"),
            ):
                rc = pub.main(
                    [
                        "publish",
                        "--repo",
                        "acme/demo",
                        "--issue",
                        "39",
                        "--title",
                        "spec(#39): New",
                        "--body-file",
                        str(body_file),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 0)

            with mock.patch.object(
                pub,
                "find_open_pr",
                return_value={"number": 77, "url": "https://github.com/acme/demo/pull/77"},
            ):
                rc2 = pub.main(
                    [
                        "publish",
                        "--repo",
                        "acme/demo",
                        "--issue",
                        "39",
                        "--title",
                        "spec(#39): Update",
                        "--body-file",
                        str(body_file),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc2, 0)


if __name__ == "__main__":
    unittest.main()
