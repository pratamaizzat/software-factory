"""Unit tests for skills/intake/scripts/needs_info_action.py."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "skills"
    / "intake"
    / "scripts"
    / "needs_info_action.py"
)
SPEC = importlib.util.spec_from_file_location("needs_info_action", SCRIPT_PATH)
assert SPEC and SPEC.loader
nia = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nia)


def _issue(
    number: int = 40,
    author: str = "reporter",
    labels: list[str] | None = None,
    comments: list[dict] | None = None,
) -> dict:
    return {
        "issue_number": f"#{number}",
        "number": number,
        "issue_author": author,
        "labels": labels if labels is not None else ["factory"],
        "comments": comments or [],
    }


class TestNeedsInfoHelpers(unittest.TestCase):
    def test_format_comment_prepends_marker_and_is_idempotent(self) -> None:
        formatted = nia.format_needs_info_comment("1. What version?")
        self.assertTrue(formatted.startswith(nia.MARKER_TAG + "\n"))
        self.assertEqual(nia.format_needs_info_comment(formatted), formatted)
        with self.assertRaises(ValueError):
            nia.format_needs_info_comment("   ")

    def test_no_marker(self) -> None:
        state = nia.inspect_needs_info_state(_issue())
        self.assertEqual(state["status"], "no_marker")
        self.assertFalse(state["has_marker"])
        self.assertTrue(state["can_post_initial"])
        self.assertFalse(state["can_post_followup"])

    def test_awaiting_reply_ignores_bots_and_self_markers(self) -> None:
        issue = _issue(
            labels=["factory", "needs-info"],
            comments=[
                {
                    "author": "maintainer",
                    "author_association": "OWNER",
                    "created_at": "2026-12-28T01:00:00Z",
                    "url": "https://example.com/c1",
                    "body": f"{nia.MARKER_TAG}\n1. Repro steps?",
                },
                {
                    "author": "github-actions[bot]",
                    "author_association": "NONE",
                    "created_at": "2026-12-28T01:05:00Z",
                    "url": "https://example.com/c2",
                    "body": "Automated note",
                },
            ],
        )
        state = nia.inspect_needs_info_state(issue)
        self.assertEqual(state["status"], "awaiting_reply")
        self.assertTrue(state["has_marker"])
        self.assertTrue(state["has_needs_info_label"])
        self.assertFalse(state["can_post_initial"])
        self.assertFalse(state["can_post_followup"])

    def test_bystander_reply_allows_reeval_but_not_followup(self) -> None:
        issue = _issue(
            comments=[
                {
                    "author": "maintainer",
                    "author_association": "OWNER",
                    "created_at": "2026-12-28T01:00:00Z",
                    "url": "",
                    "body": f"{nia.MARKER_TAG}\n1. Repro steps?",
                },
                {
                    "author": "random-user",
                    "author_association": "NONE",
                    "created_at": "2026-12-28T02:00:00Z",
                    "url": "",
                    "body": "+1 same here",
                },
            ]
        )
        state = nia.inspect_needs_info_state(issue)
        self.assertEqual(state["status"], "has_new_replies")
        self.assertEqual(len(state["replies_after_marker"]), 1)
        self.assertFalse(state["author_or_collaborator_replied"])
        self.assertFalse(state["can_post_followup"])

    def test_author_or_collaborator_reply_allows_followup(self) -> None:
        for replier, assoc in [("reporter", "NONE"), ("teammate", "COLLABORATOR")]:
            with self.subTest(replier=replier, assoc=assoc):
                issue = _issue(
                    comments=[
                        {
                            "author": "maintainer",
                            "author_association": "OWNER",
                            "created_at": "2026-12-28T01:00:00Z",
                            "url": "",
                            "body": f"{nia.MARKER_TAG}\n1. Repro steps?",
                        },
                        {
                            "author": replier,
                            "author_association": assoc,
                            "created_at": "2026-12-28T02:00:00Z",
                            "url": "",
                            "body": "Here is partial info.",
                        },
                    ]
                )
                state = nia.inspect_needs_info_state(issue)
                self.assertEqual(state["status"], "has_new_replies")
                self.assertTrue(state["author_or_collaborator_replied"])
                self.assertTrue(state["can_post_followup"])


class TestNeedsInfoCli(unittest.TestCase):
    def test_check_command(self) -> None:
        payload = {"issues": [_issue(39), _issue(40)]}
        res = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "check"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual([i["status"] for i in data["issues"]], ["no_marker", "no_marker"])

    def test_post_skips_when_awaiting_reply_and_bystander(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = pathlib.Path(tmp) / "state.json"
            state_path.write_text(
                json.dumps(
                    _issue(
                        labels=["factory", "needs-info"],
                        comments=[
                            {
                                "author": "maintainer",
                                "author_association": "OWNER",
                                "created_at": "2026-12-28T01:00:00Z",
                                "url": "",
                                "body": f"{nia.MARKER_TAG}\n1. Details?",
                            }
                        ],
                    )
                ),
                encoding="utf-8",
            )
            res = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "post",
                    "--repo",
                    "acme/demo",
                    "--issue",
                    "40",
                    "--body",
                    "1. Details?",
                    "--state-json",
                    str(state_path),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            out = json.loads(res.stdout)
            self.assertEqual(out["action"], "skipped")
            self.assertEqual(out["status"], "awaiting_reply")

            # Bystander reply with --allow-followup still skips.
            state_path.write_text(
                json.dumps(
                    _issue(
                        labels=["factory", "needs-info"],
                        comments=[
                            {
                                "author": "maintainer",
                                "author_association": "OWNER",
                                "created_at": "2026-12-28T01:00:00Z",
                                "url": "",
                                "body": f"{nia.MARKER_TAG}\n1. Details?",
                            },
                            {
                                "author": "bystander",
                                "author_association": "NONE",
                                "created_at": "2026-12-28T02:00:00Z",
                                "url": "",
                                "body": "+1",
                            },
                        ],
                    )
                ),
                encoding="utf-8",
            )
            res2 = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "post",
                    "--repo",
                    "acme/demo",
                    "--issue",
                    "40",
                    "--body",
                    "Follow up?",
                    "--allow-followup",
                    "--state-json",
                    str(state_path),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertEqual(json.loads(res2.stdout)["action"], "skipped")

    def test_post_dry_run_initial_and_followup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            initial_path = pathlib.Path(tmp) / "init.json"
            initial_path.write_text(json.dumps(_issue()), encoding="utf-8")
            res = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "post",
                    "--repo",
                    "acme/demo",
                    "--issue",
                    "40",
                    "--body",
                    "1. Expected behavior?",
                    "--dry-run",
                    "--state-json",
                    str(initial_path),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            out = json.loads(res.stdout)
            self.assertEqual(out["action"], "dry_run")
            self.assertEqual(out["status"], "posted")
            self.assertIn(nia.MARKER_TAG, out["comment_body"])

            followup_path = pathlib.Path(tmp) / "followup.json"
            followup_path.write_text(
                json.dumps(
                    _issue(
                        comments=[
                            {
                                "author": "maintainer",
                                "author_association": "OWNER",
                                "created_at": "2026-12-28T01:00:00Z",
                                "url": "",
                                "body": f"{nia.MARKER_TAG}\n1. Expected behavior?",
                            },
                            {
                                "author": "reporter",
                                "author_association": "NONE",
                                "created_at": "2026-12-28T02:00:00Z",
                                "url": "",
                                "body": "Only partly sure.",
                            },
                        ]
                    )
                ),
                encoding="utf-8",
            )
            res2 = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "post",
                    "--repo",
                    "acme/demo",
                    "--issue",
                    "40",
                    "--body",
                    "1. Can you share logs?",
                    "--allow-followup",
                    "--dry-run",
                    "--state-json",
                    str(followup_path),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            out2 = json.loads(res2.stdout)
            self.assertEqual(out2["action"], "dry_run")
            self.assertEqual(out2["status"], "followup_posted")

    def test_post_and_resolve_live_mocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = pathlib.Path(tmp) / "init.json"
            state_path.write_text(json.dumps(_issue()), encoding="utf-8")

            calls: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                calls.append(cmd)
                if cmd[:3] == ["gh", "issue", "comment"]:
                    return subprocess.CompletedProcess(
                        args=cmd,
                        returncode=0,
                        stdout="https://github.com/acme/demo/issues/40#issuecomment-99\n",
                        stderr="",
                    )
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

            with mock.patch.object(nia.subprocess, "run", side_effect=fake_run):
                rc = nia.main(
                    [
                        "post",
                        "--repo",
                        "acme/demo",
                        "--issue",
                        "40",
                        "--body",
                        "1. Expected API shape?",
                        "--state-json",
                        str(state_path),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(calls[0][:3], ["gh", "issue", "comment"])
            self.assertEqual(calls[1][:3], ["gh", "label", "create"])
            self.assertEqual(calls[2][:3], ["gh", "issue", "edit"])
            self.assertIn("--add-label", calls[2])

            calls.clear()
            with mock.patch.object(nia.subprocess, "run", side_effect=fake_run):
                rc2 = nia.main(["resolve", "--repo", "acme/demo", "--issue", "40"])
            self.assertEqual(rc2, 0)
            self.assertEqual(calls[0][:3], ["gh", "issue", "edit"])
            self.assertIn("--remove-label", calls[0])


if __name__ == "__main__":
    unittest.main()
