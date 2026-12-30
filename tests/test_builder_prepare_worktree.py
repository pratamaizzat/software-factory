from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
PREPARE_PATH = REPO_ROOT / "skills" / "builder" / "scripts" / "prepare_worktree.py"
RENDER_SPEC_PATH = REPO_ROOT / "skills" / "spec-writer" / "scripts" / "render_spec.py"


def _load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


prep = _load_module("builder_prepare_worktree", PREPARE_PATH)
render_spec = _load_module("spec_writer_render_spec", RENDER_SPEC_PATH)


def _git(cwd: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _sample_spec(issue_number: int = 40) -> dict:
    return {
        "schema_version": "1.0",
        "repository": "acme/demo",
        "number": issue_number,
        "issue_number": f"#{issue_number}",
        "issue_title": "Add health check endpoint",
        "issue_url": f"https://github.com/acme/demo/issues/{issue_number}",
        "issue_type": "Feature",
        "sizing": "feature",
        "branch": f"factory/issue-{issue_number}",
        "verified_at_commit": "abc1234",
        "problem_statement": "Service lacks a lightweight health check endpoint.",
        "goals": ["Expose GET /health returning 200 OK."],
        "non_goals": ["No deep dependency probing."],
        "requirements": {
            "functional": [
                {"id": "FR-1", "ears": "The server SHALL return 200 for GET /health.", "rationale": "Readiness probe."}
            ],
            "non_functional": [],
            "edge_cases": [],
        },
        "acceptance_criteria": [
            {
                "id": "AC-1",
                "traces_to": ["FR-1"],
                "given": "The server is running",
                "when": "A client requests GET /health",
                "then": "HTTP 200 with JSON ok=true is returned",
            }
        ],
        "technical_design": {
            "current_behavior": "Returns 404 for /health.",
            "proposed_design": {"summary": "Register a /health route handler.", "mermaid_diagram": None},
            "affected_modules": [
                {
                    "path": "src/server.py",
                    "symbol": "handle_health",
                    "change_type": "modify",
                    "summary": "Add /health handler",
                    "contract_changes": "New GET /health endpoint",
                }
            ],
            "data_and_migration": "N/A",
            "security_and_rollout": "N/A",
            "decisions": [
                {
                    "id": "DEC-1",
                    "topic": "Response payload shape",
                    "chosen": "{\"ok\": true}",
                    "from_open_decision": False,
                    "rationale": "Matches existing status endpoints.",
                    "evidence": ["src/server.py existing JSON helper"],
                    "alternatives": [{"option": "Plain text OK", "rejected_reason": "Inconsistent with JSON API."}],
                }
            ],
            "testing_seams": [
                {
                    "id": "TEST-1",
                    "traces_to": ["AC-1"],
                    "test_type": "unit",
                    "seam": "handle_health()",
                    "description": "Verify 200 OK JSON body.",
                    "command": "python3 -m unittest",
                },
                {
                    "id": "TEST-2",
                    "traces_to": ["FR-1"],
                    "test_type": "integration",
                    "seam": "HTTP /health",
                    "description": "Verify route dispatch.",
                    "command": "python3 -m unittest",
                },
            ],
        },
        "tasks": [
            {
                "id": "TASK-2",
                "title": "Wire /health route",
                "files": ["src/server.py"],
                "depends_on": ["TASK-1"],
                "traces_to": ["FR-1", "AC-1"],
                "verification": "python3 -m unittest",
            },
            {
                "id": "TASK-1",
                "title": "Add handle_health helper",
                "files": ["src/health.py"],
                "depends_on": [],
                "traces_to": ["FR-1", "TEST-1"],
                "verification": "python3 -m unittest",
            },
        ],
    }


def _sample_config() -> dict:
    return {
        "schema_version": "1.0",
        "project": {
            "name": "demo",
            "stacks": ["python"],
            "default_branch": "main",
            "conventions": ["AGENTS.md"],
        },
        "issue_tracker": {"default_label": "factory", "needs_info_label": "needs-info"},
        "checks": {
            "script": ".factory/check.sh",
            "fast_steps": ["lint"],
            "full_steps": ["test"],
            "ci_only_skipped": [],
        },
        "reviews": {"always": ["code", "security"], "conditional": []},
        "builder": {"max_check_retries": 4, "max_review_cycles": 2},
        "evidence": {"asset_host": "none", "preview_command": None},
        "approver": {"auto_merge_enabled": False, "merge_method": "squash", "require_human_globs": []},
    }


def _init_repo_with_origin(tmp: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    origin = tmp / "origin.git"
    repo = tmp / "repo"
    origin.mkdir()
    repo.mkdir()
    subprocess.run(["git", "init", "--bare", str(origin)], capture_output=True, text=True, check=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test Bot")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "remote", "add", "origin", str(origin))

    (repo / ".gitignore").write_text(".factory/runs/\n", encoding="utf-8")
    (repo / ".factory").mkdir()
    (repo / ".factory" / "config.json").write_text(json.dumps(_sample_config(), indent=2) + "\n", encoding="utf-8")
    check_sh = repo / ".factory" / "check.sh"
    check_sh.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    os.chmod(check_sh, 0o755)
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    _git(repo, "push", "-u", "origin", "main")
    return repo, origin


class PrepareWorktreeTests(unittest.TestCase):
    def test_extract_spec_from_render_spec_pr_body(self) -> None:
        spec = _sample_spec(40)
        body = render_spec.render_pr_body(spec, embed_json=True)
        extracted = prep.extract_spec_from_pr_body(body)
        self.assertIsNotNone(extracted)
        assert extracted is not None
        self.assertEqual(extracted["number"], 40)
        self.assertEqual(extracted["tasks"][0]["id"], "TASK-2")

    def test_extract_spec_returns_none_when_missing_or_invalid(self) -> None:
        self.assertIsNone(prep.extract_spec_from_pr_body("No embedded spec here."))
        bad = "<summary>Machine Spec (JSON — spec-1.json)</summary>\n\n```json\n{bad\n```"
        self.assertIsNone(prep.extract_spec_from_pr_body(bad))

    def test_topological_sort_and_test_mapping(self) -> None:
        spec = _sample_spec(40)
        ordered = prep.topological_sort_tasks(spec["tasks"])
        self.assertEqual([t["id"] for t in ordered], ["TASK-1", "TASK-2"])

        mapped = prep.map_tasks_to_tests(ordered, spec["technical_design"]["testing_seams"])
        self.assertEqual(mapped[0]["id"], "TASK-1")
        # TASK-1 references TEST-1 directly and FR-1 (shared with TEST-2)
        self.assertEqual(mapped[0]["test_ids"], ["TEST-1", "TEST-2"])
        self.assertEqual(mapped[0]["tdd_mode"], "strict")
        self.assertEqual(mapped[1]["id"], "TASK-2")
        self.assertEqual(mapped[1]["test_ids"], ["TEST-1", "TEST-2"])
        self.assertEqual(mapped[1]["tdd_mode"], "strict")

        # Explicit tdd_mode passes through
        ordered[0]["tdd_mode"] = "verify_after"
        ordered[1]["tdd_mode"] = "none"
        mapped_modes = prep.map_tasks_to_tests(ordered, spec["technical_design"]["testing_seams"])
        self.assertEqual([m["tdd_mode"] for m in mapped_modes], ["verify_after", "none"])

    def test_topological_sort_rejects_cycle(self) -> None:
        cyclic = [
            {"id": "TASK-1", "depends_on": ["TASK-2"]},
            {"id": "TASK-2", "depends_on": ["TASK-1"]},
        ]
        with self.assertRaises(ValueError):
            prep.topological_sort_tasks(cyclic)

    def test_prepare_worktree_creates_reuses_tracks_tasks_and_preserves_dirty_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = pathlib.Path(tmpdir)
            repo, _origin = _init_repo_with_origin(tmp)

            # Create factory/issue-40 on origin via a temp branch then switch back to main
            _git(repo, "checkout", "-b", "factory/issue-40")
            _git(repo, "commit", "--allow-empty", "-m", "chore(factory): draft spec for #40")
            _git(repo, "push", "-u", "origin", "factory/issue-40")
            _git(repo, "checkout", "main")
            _git(repo, "branch", "-D", "factory/issue-40")

            # Dirty the user's main checkout to prove isolation
            (repo / "README.md").write_text("dirty user edit\n", encoding="utf-8")

            # Cache spec in .factory/runs/
            runs_dir = repo / ".factory" / "runs"
            runs_dir.mkdir(parents=True)
            (runs_dir / "spec-40.json").write_text(json.dumps(_sample_spec(40), indent=2) + "\n", encoding="utf-8")

            result = prep.prepare_worktree(issue_number=40, repo_dir=str(repo))
            self.assertTrue(result["worktree_created"])
            self.assertFalse(result["worktree_reused"])
            self.assertEqual(result["branch"], "factory/issue-40")
            self.assertEqual(result["max_check_retries"], 4)
            self.assertEqual(result["completed_task_ids"], [])
            self.assertEqual(result["remaining_task_ids"], ["TASK-1", "TASK-2"])
            self.assertIsNotNone(result["check_script_in_worktree"])
            self.assertTrue(result["check_script_executable_in_worktree"])

            # Main checkout stayed untouched on main with dirty edit
            self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "dirty user edit\n")
            self.assertEqual(_git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "main")

            # Commit TASK-1 inside worktree and re-prepare to confirm reuse + resume tracking
            wt = pathlib.Path(result["worktree_dir"])
            (wt / "health.py").write_text("def ok(): return True\n", encoding="utf-8")
            _git(wt, "add", "health.py")
            _git(wt, "commit", "-m", "feat(#40): TASK-1 Add handle_health helper")

            resumed = prep.prepare_worktree(issue_number=40, repo_dir=str(repo), no_fetch=True)
            self.assertFalse(resumed["worktree_created"])
            self.assertTrue(resumed["worktree_reused"])
            self.assertEqual(resumed["completed_task_ids"], ["TASK-1"])
            self.assertEqual(resumed["remaining_task_ids"], ["TASK-2"])

            cleaned = prep.cleanup_worktree(issue_number=40, repo_dir=str(repo))
            self.assertTrue(cleaned["removed"])
            self.assertFalse(wt.exists())
            # Branch remains intact after cleanup
            self.assertEqual(_git(repo, "rev-parse", "--verify", "refs/heads/factory/issue-40").returncode, 0)

    def test_prepare_worktree_falls_back_to_pr_body_spec_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = pathlib.Path(tmpdir)
            repo, _origin = _init_repo_with_origin(tmp)
            spec = _sample_spec(41)
            pr_body = render_spec.render_pr_body(spec, embed_json=True)

            def fake_graphql(_query: str, variables: dict) -> dict:
                self.assertEqual(variables["branch"], "factory/issue-41")
                return {
                    "data": {
                        "repository": {
                            "pullRequests": {
                                "nodes": [
                                    {
                                        "number": 99,
                                        "title": "spec: health check",
                                        "url": "https://github.com/acme/demo/pull/99",
                                        "isDraft": True,
                                        "baseRefName": "main",
                                        "headRefName": "factory/issue-41",
                                        "body": pr_body,
                                    }
                                ]
                            }
                        }
                    }
                }

            result = prep.prepare_worktree(
                issue_number=41,
                repo_dir=str(repo),
                repo="acme/demo",
                allow_create_branch=True,
                no_fetch=True,
                graphql_runner=fake_graphql,
            )
            self.assertEqual(result["spec_source"], "draft_pr_extracted")
            self.assertTrue(result["branch_created"])
            self.assertEqual(result["pr"]["number"], 99)
            self.assertTrue((repo / ".factory" / "runs" / "spec-41.json").is_file())
            prep.cleanup_worktree(issue_number=41, repo_dir=str(repo))

    def test_inspect_intake_handoff_cap_and_issue_matching(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            runs = repo / ".factory" / "runs"
            runs.mkdir(parents=True)

            # Matching and within 12,000-char cap
            (runs / "intake-handoff.json").write_text(
                json.dumps(
                    {
                        "target_issue": {"number": 40, "issue_number": "#40"},
                        "raw_issue_body": "Add health endpoint",
                        "comments": [{"author": "alice", "body": "Return JSON"}],
                    }
                ),
                encoding="utf-8",
            )
            ok_info = prep._inspect_intake_handoff(repo, 40)
            self.assertTrue(ok_info["matches_issue"])
            self.assertTrue(ok_info["within_preflight_cap"])
            self.assertEqual(ok_info["comment_count"], 1)
            self.assertEqual(ok_info["raw_chars"], len("Add health endpoint") + len("Return JSON"))

            # Different issue number -> ignored
            other = prep._inspect_intake_handoff(repo, 99)
            self.assertFalse(other["matches_issue"])
            self.assertIsNone(other["path"])

            # Over 12,000-char cap -> flagged within_preflight_cap: False
            (runs / "intake-handoff.json").write_text(
                json.dumps(
                    {
                        "target_issue": {"number": 40},
                        "raw_issue_body": "x" * 12001,
                        "comments": [],
                    }
                ),
                encoding="utf-8",
            )
            big_info = prep._inspect_intake_handoff(repo, 40)
            self.assertTrue(big_info["matches_issue"])
            self.assertFalse(big_info["within_preflight_cap"])
            self.assertEqual(big_info["raw_chars"], 12001)


if __name__ == "__main__":
    unittest.main()
