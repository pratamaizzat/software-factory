"""Unit tests for skills/ingest/scripts/fetch_issues.py (lossless v2)."""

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
    / "ingest"
    / "scripts"
    / "fetch_issues.py"
)
SPEC = importlib.util.spec_from_file_location("fetch_issues", SCRIPT_PATH)
assert SPEC and SPEC.loader
fetch_issues = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch_issues)


def _make_issue(
    number: int,
    *,
    title: str | None = None,
    body: str = "Body text",
    author: str | None = "reporter",
    issue_type: str | None = None,
    labels: list[str] | None = None,
    linked_branches: list[str] | None = None,
    closing_prs: list[dict] | None = None,
    timeline: list[dict] | None = None,
    comments_total: int = 0,
    comments_nodes: list[dict] | None = None,
    comments_has_next: bool = False,
    comments_end_cursor: str | None = None,
) -> dict:
    return {
        "number": number,
        "title": title or f"Issue {number}",
        "url": f"https://github.com/acme/demo/issues/{number}",
        "state": "OPEN",
        "createdAt": "2026-12-28T00:00:00Z",
        "updatedAt": "2026-12-28T00:00:00Z",
        "body": body,
        "author": {"login": author} if author is not None else None,
        "issueType": {"name": issue_type} if issue_type else None,
        "labels": {"nodes": [{"name": lbl} for lbl in (labels or ["factory"])]},
        "comments": {
            "totalCount": comments_total,
            "pageInfo": {
                "hasNextPage": comments_has_next,
                "endCursor": comments_end_cursor,
            },
            "nodes": comments_nodes or [],
        },
        "linkedBranches": {
            "nodes": [{"ref": {"name": name}} for name in (linked_branches or [])]
        },
        "closedByPullRequestsReferences": {"nodes": closing_prs or []},
        "timelineItems": {"nodes": timeline or []},
    }


class TestRepoParsingAndDetection(unittest.TestCase):
    def test_parse_repo_spec_variants(self) -> None:
        cases = [
            ("pratamaizzat/ot-mcp-gate", ("pratamaizzat", "ot-mcp-gate")),
            ("https://github.com/pratamaizzat/ot-mcp-gate", ("pratamaizzat", "ot-mcp-gate")),
            ("https://github.com/pratamaizzat/ot-mcp-gate.git", ("pratamaizzat", "ot-mcp-gate")),
            ("https://github.com/pratamaizzat/ot-mcp-gate/issues", ("pratamaizzat", "ot-mcp-gate")),
            ("git@github.com:pratamaizzat/ot-mcp-gate.git", ("pratamaizzat", "ot-mcp-gate")),
            ("ssh://git@github.com/pratamaizzat/ot-mcp-gate.git", ("pratamaizzat", "ot-mcp-gate")),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(fetch_issues.parse_repo_spec(raw), expected)

    def test_parse_repo_spec_invalid(self) -> None:
        for bad in ["", "just-a-name", "https://github.com/only-owner", "owner/bad repo"]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    fetch_issues.parse_repo_spec(bad)

    def test_detect_repo_from_real_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", tmp], check=True, capture_output=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    tmp,
                    "remote",
                    "add",
                    "origin",
                    "https://github.com/pratamaizzat/ot-mcp-gate.git",
                ],
                check=True,
                capture_output=True,
            )
            self.assertEqual(fetch_issues.detect_repo(tmp), ("pratamaizzat", "ot-mcp-gate"))

    def test_detect_repo_falls_back_to_gh(self) -> None:
        git_fail = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="no origin")
        gh_ok = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="acme/widget\n", stderr=""
        )
        with mock.patch.object(fetch_issues.subprocess, "run", side_effect=[git_fail, gh_ok]):
            self.assertEqual(fetch_issues.detect_repo("/nonexistent"), ("acme", "widget"))

    def test_detect_repo_raises_clear_error(self) -> None:
        fail = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="nope")
        with mock.patch.object(fetch_issues.subprocess, "run", side_effect=[fail, fail]):
            with self.assertRaises(RuntimeError) as ctx:
                fetch_issues.detect_repo("/nonexistent")
            self.assertIn("--repo", str(ctx.exception))


class TestNormalizationLossless(unittest.TestCase):
    def test_resolve_issue_type_precedence(self) -> None:
        self.assertEqual(
            fetch_issues.resolve_issue_type(
                _make_issue(1, issue_type="Task", labels=["bug"], title="[Feature]: X")
            ),
            "Task",
        )
        self.assertEqual(
            fetch_issues.resolve_issue_type(
                _make_issue(2, labels=["factory", "bug"], title="[Feature]: X")
            ),
            "Bug",
        )
        self.assertEqual(
            fetch_issues.resolve_issue_type(
                _make_issue(3, labels=["factory", "enhancement"], title="[Bug]: X")
            ),
            "Feature",
        )
        self.assertEqual(
            fetch_issues.resolve_issue_type(_make_issue(4, title="[Bug]: crash")),
            "Bug",
        )
        self.assertEqual(
            fetch_issues.resolve_issue_type(_make_issue(5, title="[Feature]: add flag")),
            "Feature",
        )
        self.assertEqual(
            fetch_issues.resolve_issue_type(_make_issue(6, title="General question")),
            "Unknown",
        )

    def test_extract_mentions_and_development_dedup(self) -> None:
        pr_ref = {
            "__typename": "PullRequest",
            "number": 99,
            "title": "Fix bug",
            "state": "OPEN",
            "url": "https://github.com/acme/demo/pull/99",
        }
        issue_ref = {
            "__typename": "Issue",
            "number": 12,
            "title": "Related issue",
            "state": "OPEN",
            "url": "https://github.com/acme/demo/issues/12",
        }
        node = _make_issue(
            42,
            linked_branches=["fix/42", "fix/42"],
            closing_prs=[pr_ref],
            timeline=[
                {"__typename": "CrossReferencedEvent", "willCloseTarget": True, "source": pr_ref},
                {"__typename": "CrossReferencedEvent", "willCloseTarget": False, "source": issue_ref},
                {"__typename": "CrossReferencedEvent", "willCloseTarget": False, "source": issue_ref},
                {"__typename": "ConnectedEvent", "subject": pr_ref},
                {
                    "__typename": "ConnectedEvent",
                    "subject": {
                        "__typename": "PullRequest",
                        "number": 100,
                        "title": "Connected PR",
                        "state": "MERGED",
                        "url": "https://github.com/acme/demo/pull/100",
                    },
                },
            ],
        )
        mentions = fetch_issues.extract_mentions(node)
        self.assertEqual(len(mentions), 2)
        self.assertEqual([m["number"] for m in mentions], [99, 12])

        dev = fetch_issues.extract_development(node)
        self.assertEqual([d["kind"] for d in dev], ["Branch", "PullRequest", "PullRequest"])
        self.assertEqual(dev[0]["name"], "fix/42")
        self.assertEqual([d["number"] for d in dev[1:]], [99, 100])

    def test_build_payload_is_lossless_and_preserves_author_labels_association(self) -> None:
        clean_issue = _make_issue(
            1,
            title="[Bug]: Clean",
            author="alice",
            labels=["factory", "needs-info"],
            comments_total=1,
            comments_nodes=[
                {
                    "author": {"login": "bob"},
                    "authorAssociation": "COLLABORATOR",
                    "createdAt": "2026-12-28T10:00:00Z",
                    "url": "https://github.com/acme/demo/issues/1#issuecomment-1",
                    "body": "Here are the repro steps.",
                }
            ],
        )
        branch_issue = _make_issue(
            2,
            title="[Bug]: Branched",
            author=None,
            linked_branches=["fix/issue-2"],
        )
        pr_issue = _make_issue(
            3,
            title="[Feature]: With PR",
            closing_prs=[
                {
                    "number": 55,
                    "title": "Implement 3",
                    "state": "OPEN",
                    "url": "https://github.com/acme/demo/pull/55",
                }
            ],
        )
        payload = fetch_issues.build_payload(
            "acme",
            "demo",
            [clean_issue, branch_issue, pr_issue],
            filters={"state": "OPEN", "label": "factory", "sort": "asc"},
            pagination={"limit": 10, "page_size": 10, "cursor": None, "has_next_page": False, "end_cursor": None},
        )
        self.assertNotIn("skipped", payload)
        self.assertEqual(payload["summary"], {"total_matched": 3})
        self.assertEqual([i["number"] for i in payload["issues"]], [1, 2, 3])
        self.assertEqual(payload["issues"][0]["issue_author"], "alice")
        self.assertEqual(payload["issues"][0]["labels"], ["factory", "needs-info"])
        self.assertEqual(payload["issues"][0]["comments"][0]["author_association"], "COLLABORATOR")
        self.assertEqual(payload["issues"][1]["issue_author"], "ghost")
        self.assertEqual(payload["issues"][1]["issue_development"], [{"kind": "Branch", "name": "fix/issue-2"}])
        self.assertEqual(payload["issues"][2]["issue_development"][0]["number"], 55)


class TestPagination(unittest.TestCase):
    def test_default_limit_stops_at_10_with_cursor(self) -> None:
        calls: list[dict] = []

        def fake_runner(query: str, variables: dict) -> dict:
            calls.append(variables)
            batch = variables["first"]
            return {
                "data": {
                    "repository": {
                        "issues": {
                            "pageInfo": {"hasNextPage": True, "endCursor": "cursor-page-1"},
                            "nodes": [_make_issue(n) for n in range(1, batch + 1)],
                        }
                    }
                }
            }

        nodes, pagination = fetch_issues.fetch_issues(
            "acme", "demo", graphql_runner=fake_runner
        )
        self.assertEqual(len(nodes), 10)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["first"], 10)
        self.assertEqual(calls[0]["direction"], "ASC")
        self.assertTrue(pagination["has_next_page"])
        self.assertEqual(pagination["end_cursor"], "cursor-page-1")

    def test_sort_default_is_asc_and_desc_override(self) -> None:
        self.assertEqual(fetch_issues.build_arg_parser().parse_args([]).sort, "asc")
        directions: list[str] = []

        def fake_runner(query: str, variables: dict) -> dict:
            directions.append(variables["direction"])
            return {
                "data": {
                    "repository": {
                        "issues": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [],
                        }
                    }
                }
            }

        fetch_issues.fetch_issues("acme", "demo", graphql_runner=fake_runner)
        fetch_issues.fetch_issues("acme", "demo", sort="desc", graphql_runner=fake_runner)
        self.assertEqual(directions, ["ASC", "DESC"])

    def test_limit_zero_fetches_all_pages(self) -> None:
        pages = [
            {
                "data": {
                    "repository": {
                        "issues": {
                            "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                            "nodes": [_make_issue(1), _make_issue(2)],
                        }
                    }
                }
            },
            {
                "data": {
                    "repository": {
                        "issues": {
                            "pageInfo": {"hasNextPage": False, "endCursor": "c2"},
                            "nodes": [_make_issue(3)],
                        }
                    }
                }
            },
        ]
        seen_cursors: list[str | None] = []

        def fake_runner(query: str, variables: dict) -> dict:
            seen_cursors.append(variables["after"])
            return pages[len(seen_cursors) - 1]

        nodes, pagination = fetch_issues.fetch_issues(
            "acme", "demo", limit=0, page_size=2, graphql_runner=fake_runner
        )
        self.assertEqual([n["number"] for n in nodes], [1, 2, 3])
        self.assertEqual(seen_cursors, [None, "c1"])
        self.assertFalse(pagination["has_next_page"])

    def test_comment_pagination_collects_over_100_comments(self) -> None:
        page1_comments = [
            {"author": {"login": "alice"}, "authorAssociation": "NONE", "createdAt": "2026-12-01T00:00:00Z", "url": "", "body": f"c{i}"}
            for i in range(100)
        ]
        page2_comments = [
            {"author": {"login": "bob"}, "authorAssociation": "MEMBER", "createdAt": "2026-12-02T00:00:00Z", "url": "", "body": f"c{i}"}
            for i in range(100, 125)
        ]

        def fake_runner(query: str, variables: dict) -> dict:
            if "issue(number:" in query:
                self.assertEqual(variables["after"], "cmt-cursor-1")
                return {
                    "data": {
                        "repository": {
                            "issue": {
                                "comments": {
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": page2_comments,
                                }
                            }
                        }
                    }
                }
            return {
                "data": {
                    "repository": {
                        "issues": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                _make_issue(
                                    7,
                                    comments_total=125,
                                    comments_nodes=page1_comments,
                                    comments_has_next=True,
                                    comments_end_cursor="cmt-cursor-1",
                                )
                            ],
                        }
                    }
                }
            }

        nodes, _ = fetch_issues.fetch_issues("acme", "demo", graphql_runner=fake_runner)
        self.assertEqual(len(nodes[0]["comments"]["nodes"]), 125)
        self.assertEqual(nodes[0]["comments"]["totalCount"], 125)
        self.assertEqual(nodes[0]["comments"]["nodes"][-1]["authorAssociation"], "MEMBER")


class TestMarkdownRendering(unittest.TestCase):
    def test_render_markdown_dynamic_fence_and_no_skipped_section(self) -> None:
        issue = _make_issue(
            39,
            title="[Bug]: Expired session",
            body="Logs:\n```\nline 1\n```\nEnd.",
            comments_total=1,
            comments_nodes=[
                {
                    "author": {"login": "alice"},
                    "authorAssociation": "NONE",
                    "createdAt": "2026-12-28T10:00:00Z",
                    "url": "https://github.com/acme/demo/issues/39#issuecomment-1",
                    "body": "Confirmed on 0.2.1.\nMore details.",
                }
            ],
        )
        linked_issue = _make_issue(41, title="[Bug]: Already started", linked_branches=["fix/41"])
        payload = fetch_issues.build_payload(
            "acme",
            "demo",
            [issue, linked_issue],
            filters={"state": "OPEN", "label": "factory", "sort": "asc"},
            pagination={"limit": 10, "page_size": 10, "cursor": None, "has_next_page": True, "end_cursor": "abc123"},
        )
        md = fetch_issues.render_markdown(payload)
        self.assertIn("## Summary", md)
        self.assertIn("- Total matched: 2 issues", md)
        self.assertNotIn("Skipped (Linked PR/Branch)", md)
        self.assertNotIn("Eligible:", md)
        self.assertNotIn("## Skipped", md)
        self.assertIn("`abc123`", md)
        self.assertIn("## Issues", md)
        self.assertIn("Issue number: #39", md)
        self.assertIn("Issue number: #41", md)
        self.assertIn("Issue development: branch:fix/41", md)
        self.assertIn("````markdown\nLogs:\n```\nline 1\n```\nEnd.\n````", md)
        self.assertIn("@alice (2026-12-28): Confirmed on 0.2.1.", md)

    def test_render_markdown_empty_issues(self) -> None:
        payload = fetch_issues.build_payload(
            "acme",
            "demo",
            [],
            filters={"state": "OPEN", "label": "factory", "sort": "asc"},
            pagination={"limit": 10, "page_size": 10, "cursor": None, "has_next_page": False, "end_cursor": None},
        )
        md = fetch_issues.render_markdown(payload)
        self.assertIn("- Total matched: 0 issues", md)
        self.assertIn("## Issues\n\nNone", md)
        self.assertNotIn("## Skipped", md)


if __name__ == "__main__":
    unittest.main()
