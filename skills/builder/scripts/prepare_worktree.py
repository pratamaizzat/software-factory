#!/usr/bin/env python3
"""Isolated worktree & spec preparation helper for the software-factory builder skill.

Uses only the Python standard library plus `git` (and authenticated `gh` CLI only when
falling back to extract an embedded spec JSON from an open Draft PR).
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import pathlib
import re
import subprocess
import sys
from typing import Any, Callable

TASK_ID_IN_SUBJECT_RE = re.compile(r"\b(TASK-\d+)\b")
RAW_ISSUE_PREFLIGHT_CHAR_CAP = 12000
MACHINE_SPEC_SECTION_RE = re.compile(
    r"<summary>\s*Machine Spec\s*\(JSON[^)]*\)\s*</summary>\s*(?P<fence>`{3,})json\s*\n(?P<body>.*?)\n(?P=fence)",
    re.DOTALL,
)

OPEN_PR_SPEC_QUERY = """
query($owner: String!, $repo: String!, $branch: String!) {
  repository(owner: $owner, name: $repo) {
    pullRequests(headRefName: $branch, states: [OPEN], first: 5) {
      nodes {
        number
        title
        url
        isDraft
        baseRefName
        headRefName
        body
      }
    }
  }
}
""".strip()

GraphQLRunner = Callable[[str, dict[str, Any]], dict[str, Any]]


def _run_git(args: list[str], cwd: str | pathlib.Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _run_graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    res = subprocess.run(
        ["gh", "api", "graphql", "--input", "-"],
        input=json.dumps({"query": query, "variables": variables}),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
        raise RuntimeError(f"gh api graphql failed: {detail}")
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON returned by gh api graphql: {exc}") from exc
    if data.get("errors"):
        messages = "; ".join(str(err.get("message", err)) for err in data["errors"])
        raise RuntimeError(f"GitHub GraphQL error: {messages}")
    return data


def _parse_github_repo_from_remote(repo_dir: pathlib.Path) -> str | None:
    res = _run_git(["remote", "get-url", "origin"], repo_dir)
    if res.returncode != 0:
        return None
    url = res.stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/\s]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else None


def _split_repo(repo: str) -> tuple[str, str]:
    parts = [p.strip() for p in repo.strip().split("/") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"Expected --repo in owner/repo format, got {repo!r}.")
    return parts[0], parts[1]


def extract_spec_from_pr_body(body: str) -> dict[str, Any] | None:
    """Extract and parse embedded `Machine Spec (JSON — spec-<N>.json)` from PR body."""
    if not body:
        return None
    match = MACHINE_SPEC_SECTION_RE.search(body)
    if not match:
        return None
    raw_json = match.group("body").strip()
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def fetch_open_pr_for_branch(
    repo: str,
    branch: str,
    *,
    graphql_runner: GraphQLRunner = _run_graphql,
) -> dict[str, Any] | None:
    """Return metadata + body for the first open PR matching `branch`, or None."""
    owner, name = _split_repo(repo)
    resp = graphql_runner(OPEN_PR_SPEC_QUERY, {"owner": owner, "repo": name, "branch": branch})
    nodes = (
        (((resp.get("data") or {}).get("repository")) or {}).get("pullRequests") or {}
    ).get("nodes") or []
    if not nodes or not isinstance(nodes[0], dict):
        return None
    pr = nodes[0]
    return {
        "number": pr.get("number"),
        "title": pr.get("title") or "",
        "url": pr.get("url") or "",
        "is_draft": bool(pr.get("isDraft", False)),
        "base_ref": pr.get("baseRefName") or "",
        "head_ref": pr.get("headRefName") or branch,
        "body": pr.get("body") or "",
    }


def topological_sort_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministically sort tasks in DAG order (Kahn's algorithm, spec order tie-break)."""
    index_by_id: dict[str, int] = {}
    task_by_id: dict[str, dict[str, Any]] = {}
    for idx, task in enumerate(tasks):
        tid = task.get("id")
        if not isinstance(tid, str) or not tid:
            raise ValueError(f"Task at index {idx} is missing a valid string 'id'.")
        if tid in task_by_id:
            raise ValueError(f"Duplicate task ID: {tid}.")
        index_by_id[tid] = idx
        task_by_id[tid] = task

    indegree: dict[str, int] = {tid: 0 for tid in task_by_id}
    dependents: dict[str, list[str]] = {tid: [] for tid in task_by_id}

    for tid, task in task_by_id.items():
        deps = task.get("depends_on") or []
        if not isinstance(deps, list):
            raise ValueError(f"Task {tid} 'depends_on' must be a list.")
        seen: set[str] = set()
        for dep in deps:
            if dep not in task_by_id:
                raise ValueError(f"Task {tid} depends on unknown task ID: {dep!r}.")
            if dep in seen:
                continue
            seen.add(dep)
            dependents[dep].append(tid)
            indegree[tid] += 1

    # Maintain spec-order priority using a sorted list of ready indices.
    ready: list[int] = sorted(index_by_id[tid] for tid, deg in indegree.items() if deg == 0)
    ordered: list[dict[str, Any]] = []
    while ready:
        cur_idx = ready.pop(0)
        cur_task = tasks[cur_idx]
        cur_id = cur_task["id"]
        ordered.append(cur_task)
        for nxt in dependents[cur_id]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(index_by_id[nxt])
                ready.sort()

    if len(ordered) != len(tasks):
        remaining = [tid for tid, deg in indegree.items() if deg > 0]
        raise ValueError(f"Task dependency cycle detected involving: {', '.join(remaining)}.")

    return ordered


def map_tasks_to_tests(
    ordered_tasks: list[dict[str, Any]],
    testing_seams: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Map each task to relevant TEST-* seams via direct or AC-*/FR-* trace overlap."""
    seam_by_id: dict[str, dict[str, Any]] = {}
    for seam in testing_seams:
        sid = seam.get("id")
        if isinstance(sid, str) and sid:
            seam_by_id[sid] = seam

    mapped: list[dict[str, Any]] = []
    for task in ordered_tasks:
        task_traces = [t for t in (task.get("traces_to") or []) if isinstance(t, str)]
        task_trace_set = set(task_traces)
        matched_ids: list[str] = []
        seen: set[str] = set()

        # 1. Direct TEST-* references first (in task order).
        for ref in task_traces:
            if ref in seam_by_id and ref not in seen:
                matched_ids.append(ref)
                seen.add(ref)

        # 2. Seams whose traces_to overlap task's AC-*/FR-*/NFR-*/EC-* refs.
        shared_refs = {r for r in task_trace_set if not r.startswith("TEST-")}
        for seam in testing_seams:
            sid = seam.get("id")
            if not isinstance(sid, str) or sid in seen:
                continue
            seam_traces = {t for t in (seam.get("traces_to") or []) if isinstance(t, str)}
            if seam_traces & shared_refs:
                matched_ids.append(sid)
                seen.add(sid)

        mapped.append(
            {
                "id": task["id"],
                "title": task.get("title") or "",
                "files": list(task.get("files") or []),
                "depends_on": list(task.get("depends_on") or []),
                "traces_to": task_traces,
                "tdd_mode": task.get("tdd_mode") or "strict",
                "verification": task.get("verification") or "",
                "test_ids": matched_ids,
                "tests": [
                    {
                        "id": sid,
                        "test_type": seam_by_id[sid].get("test_type") or "",
                        "seam": seam_by_id[sid].get("seam") or "",
                        "command": seam_by_id[sid].get("command") or "",
                        "description": seam_by_id[sid].get("description") or "",
                    }
                    for sid in matched_ids
                ],
            }
        )
    return mapped


def _list_worktrees(repo_dir: pathlib.Path) -> list[dict[str, str]]:
    res = _run_git(["worktree", "list", "--porcelain"], repo_dir)
    if res.returncode != 0:
        return []
    entries: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in res.stdout.splitlines():
        if not line.strip():
            if current:
                entries.append(current)
                current = {}
            continue
        if line.startswith("worktree "):
            current["path"] = str(pathlib.Path(line[len("worktree ") :].strip()).resolve())
        elif line.startswith("branch "):
            ref = line[len("branch ") :].strip()
            prefix = "refs/heads/"
            current["branch"] = ref[len(prefix) :] if ref.startswith(prefix) else ref
        elif line.startswith("HEAD "):
            current["head"] = line[len("HEAD ") :].strip()
    if current:
        entries.append(current)
    return entries


def _resolve_base_ref(repo_dir: pathlib.Path, default_branch: str) -> str:
    remote_ref = f"refs/remotes/origin/{default_branch}"
    if _run_git(["rev-parse", "--verify", remote_ref], repo_dir).returncode == 0:
        return f"origin/{default_branch}"
    return default_branch


def detect_completed_tasks(
    worktree_dir: pathlib.Path,
    base_ref: str,
    task_ids: list[str],
) -> tuple[list[str], list[dict[str, str]]]:
    """Scan commits in `<base_ref>..HEAD` for TASK-<n> markers in commit subjects."""
    res = _run_git(["log", f"{base_ref}..HEAD", "--format=%H%x1f%s"], worktree_dir)
    if res.returncode != 0:
        return [], []
    valid_ids = set(task_ids)
    seen: collections.OrderedDict[str, str] = collections.OrderedDict()
    commits: list[dict[str, str]] = []
    for line in res.stdout.splitlines():
        if "\x1f" not in line:
            continue
        sha, subject = line.split("\x1f", 1)
        commits.append({"commit": sha[:12], "subject": subject})
        for tid in TASK_ID_IN_SUBJECT_RE.findall(subject):
            if tid in valid_ids and tid not in seen:
                seen[tid] = sha[:12]
    completed = [tid for tid in task_ids if tid in seen]
    return completed, commits


def _inspect_intake_handoff(repo_dir: pathlib.Path, issue_number: int) -> dict[str, Any]:
    """Locate `.factory/runs/intake-handoff.json` if it matches `issue_number` and measure raw text size."""
    default_info: dict[str, Any] = {
        "path": None,
        "matches_issue": False,
        "raw_chars": 0,
        "comment_count": 0,
        "within_preflight_cap": False,
        "preflight_char_cap": RAW_ISSUE_PREFLIGHT_CHAR_CAP,
    }
    handoff_path = repo_dir / ".factory" / "runs" / "intake-handoff.json"
    if not handoff_path.is_file():
        return default_info
    try:
        data = json.loads(handoff_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default_info
    if not isinstance(data, dict):
        return default_info

    target = data.get("target_issue") if isinstance(data.get("target_issue"), dict) else {}
    matched = (
        target.get("number") == issue_number
        or data.get("number") == issue_number
        or data.get("issue_number") == f"#{issue_number}"
        or target.get("issue_number") == f"#{issue_number}"
    )
    if not matched:
        return default_info

    raw_body = data.get("raw_issue_body")
    if not isinstance(raw_body, str):
        raw_body = data.get("issue_body") if isinstance(data.get("issue_body"), str) else ""
    total_chars = len(raw_body)

    comments = data.get("comments") if isinstance(data.get("comments"), list) else []
    comment_count = len(comments)
    for item in comments:
        if isinstance(item, dict):
            body = item.get("body")
            if isinstance(body, str):
                total_chars += len(body)
        elif isinstance(item, str):
            total_chars += len(item)

    return {
        "path": str(handoff_path),
        "matches_issue": True,
        "raw_chars": total_chars,
        "comment_count": comment_count,
        "within_preflight_cap": total_chars <= RAW_ISSUE_PREFLIGHT_CHAR_CAP,
        "preflight_char_cap": RAW_ISSUE_PREFLIGHT_CHAR_CAP,
    }


def _load_config(repo_dir: pathlib.Path) -> tuple[dict[str, Any], pathlib.Path]:
    config_path = repo_dir / ".factory" / "config.json"
    if not config_path.is_file():
        raise FileNotFoundError(
            "Missing `.factory/config.json`. Run `/setup` first to initialize this repository."
        )
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to parse `.factory/config.json`: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("`.factory/config.json` must be a JSON object.")
    return data, config_path


def _resolve_spec(
    repo_dir: pathlib.Path,
    issue_number: int,
    branch: str,
    spec_file: str | None,
    repo_slug: str | None,
    *,
    graphql_runner: GraphQLRunner = _run_graphql,
) -> tuple[dict[str, Any], pathlib.Path, str, dict[str, Any] | None]:
    runs_spec_path = repo_dir / ".factory" / "runs" / f"spec-{issue_number}.json"
    pr_meta: dict[str, Any] | None = None

    if spec_file:
        path = pathlib.Path(spec_file).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Spec file not found: {path}")
        spec = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(spec, dict):
            raise ValueError(f"Spec file must contain a JSON object: {path}")
        return spec, path, "explicit_file", pr_meta

    if runs_spec_path.is_file():
        spec = json.loads(runs_spec_path.read_text(encoding="utf-8"))
        if not isinstance(spec, dict):
            raise ValueError(f"Spec file must contain a JSON object: {runs_spec_path}")
        return spec, runs_spec_path, "local_runs_cache", pr_meta

    effective_repo = repo_slug or _parse_github_repo_from_remote(repo_dir)
    if effective_repo:
        pr_meta = fetch_open_pr_for_branch(effective_repo, branch, graphql_runner=graphql_runner)
        if pr_meta and pr_meta.get("body"):
            extracted = extract_spec_from_pr_body(pr_meta["body"])
            if extracted is not None:
                runs_spec_path.parent.mkdir(parents=True, exist_ok=True)
                runs_spec_path.write_text(
                    json.dumps(extracted, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
                return extracted, runs_spec_path, "draft_pr_extracted", pr_meta

    raise FileNotFoundError(
        f"Could not find spec for issue #{issue_number} at `{runs_spec_path}` "
        f"or embedded in an open Draft PR for branch `{branch}`."
    )


def prepare_worktree(
    *,
    issue_number: int,
    repo_dir: str = ".",
    repo: str | None = None,
    branch: str | None = None,
    spec_file: str | None = None,
    worktree_dir: str | None = None,
    allow_create_branch: bool = False,
    no_fetch: bool = False,
    graphql_runner: GraphQLRunner = _run_graphql,
) -> dict[str, Any]:
    """Prepare or reuse an isolated git worktree and return builder execution context."""
    root = pathlib.Path(repo_dir).resolve()
    if _run_git(["rev-parse", "--git-dir"], root).returncode != 0:
        raise ValueError(f"Not a git repository: {root}")

    config, config_path = _load_config(root)
    project_cfg = config.get("project") if isinstance(config.get("project"), dict) else {}
    default_branch = str(project_cfg.get("default_branch") or "main")
    checks_cfg = config.get("checks") if isinstance(config.get("checks"), dict) else {}
    check_script_rel = str(checks_cfg.get("script") or ".factory/check.sh")

    branch_name = branch or f"factory/issue-{issue_number}"
    repo_slug = repo or _parse_github_repo_from_remote(root)

    spec, resolved_spec_path, spec_source, pr_meta = _resolve_spec(
        root,
        issue_number,
        branch_name,
        spec_file,
        repo_slug,
        graphql_runner=graphql_runner,
    )

    if not no_fetch:
        has_origin = _run_git(["remote", "get-url", "origin"], root).returncode == 0
        if has_origin:
            _run_git(["fetch", "origin", default_branch], root)
            _run_git(["fetch", "origin", branch_name], root)

    base_ref = _resolve_base_ref(root, default_branch)
    target_wt = (
        pathlib.Path(worktree_dir).expanduser().resolve()
        if worktree_dir
        else (root / ".factory" / "runs" / "worktrees" / f"issue-{issue_number}").resolve()
    )

    existing_wts = _list_worktrees(root)
    wt_by_path = {entry["path"]: entry for entry in existing_wts if "path" in entry}
    wt_by_branch = {entry["branch"]: entry for entry in existing_wts if "branch" in entry}

    reused = False
    created = False
    branch_created = False

    if str(target_wt) in wt_by_path:
        entry = wt_by_path[str(target_wt)]
        if entry.get("branch") and entry["branch"] != branch_name:
            raise RuntimeError(
                f"Worktree `{target_wt}` is already checked out on branch `{entry['branch']}` "
                f"(expected `{branch_name}`)."
            )
        reused = True
    elif branch_name in wt_by_branch:
        other_path = pathlib.Path(wt_by_branch[branch_name]["path"]).resolve()
        if other_path == root:
            raise RuntimeError(
                f"Branch `{branch_name}` is currently checked out in the main repository `{root}`. "
                "Switch your main checkout to another branch before running builder in an isolated worktree."
            )
        target_wt = other_path
        reused = True
    else:
        target_wt.parent.mkdir(parents=True, exist_ok=True)
        local_ref = f"refs/heads/{branch_name}"
        remote_ref = f"refs/remotes/origin/{branch_name}"
        has_local = _run_git(["rev-parse", "--verify", local_ref], root).returncode == 0
        has_remote = _run_git(["rev-parse", "--verify", remote_ref], root).returncode == 0

        if has_local:
            add_res = _run_git(["worktree", "add", str(target_wt), branch_name], root)
        elif has_remote:
            add_res = _run_git(
                ["worktree", "add", "-b", branch_name, "--track", str(target_wt), f"origin/{branch_name}"],
                root,
            )
        elif allow_create_branch:
            add_res = _run_git(["worktree", "add", "-b", branch_name, str(target_wt), base_ref], root)
            branch_created = True
        else:
            raise RuntimeError(
                f"Branch `{branch_name}` not found locally or on `origin`. "
                "Run `/spec-writer` first or pass `--allow-create-branch`."
            )

        if add_res.returncode != 0:
            detail = add_res.stderr.strip() or add_res.stdout.strip() or "unknown error"
            raise RuntimeError(f"git worktree add failed: {detail}")
        created = True

    tasks = spec.get("tasks") if isinstance(spec.get("tasks"), list) else []
    td = spec.get("technical_design") if isinstance(spec.get("technical_design"), dict) else {}
    testing_seams = td.get("testing_seams") if isinstance(td.get("testing_seams"), list) else []

    ordered_tasks = topological_sort_tasks(tasks) if tasks else []
    mapped_tasks = map_tasks_to_tests(ordered_tasks, testing_seams)
    task_ids = [t["id"] for t in mapped_tasks]

    completed_task_ids, branch_commits = detect_completed_tasks(target_wt, base_ref, task_ids)
    remaining_task_ids = [tid for tid in task_ids if tid not in set(completed_task_ids)]

    head_res = _run_git(["rev-parse", "--short", "HEAD"], target_wt)
    head_commit = head_res.stdout.strip() if head_res.returncode == 0 else ""

    wt_check_script = target_wt / check_script_rel
    repo_check_script = root / check_script_rel
    intake_handoff = _inspect_intake_handoff(root, issue_number)

    builder_cfg = config.get("builder") if isinstance(config.get("builder"), dict) else {}

    return {
        "schema_version": "1.0",
        "issue_number": issue_number,
        "repository": repo_slug or spec.get("repository") or "",
        "repo_dir": str(root),
        "config_path": str(config_path),
        "worktree_dir": str(target_wt),
        "worktree_created": created,
        "worktree_reused": reused,
        "branch": branch_name,
        "branch_created": branch_created,
        "default_branch": default_branch,
        "base_ref": base_ref,
        "head_commit": head_commit,
        "spec_path": str(resolved_spec_path),
        "spec_source": spec_source,
        "intake_handoff": intake_handoff,
        "pr": (
            {
                "number": pr_meta["number"],
                "url": pr_meta["url"],
                "title": pr_meta["title"],
                "is_draft": pr_meta["is_draft"],
            }
            if pr_meta
            else None
        ),
        "check_script_rel": check_script_rel,
        "check_script_in_worktree": str(wt_check_script) if wt_check_script.is_file() else None,
        "check_script_in_repo": str(repo_check_script) if repo_check_script.is_file() else None,
        "check_script_executable_in_worktree": wt_check_script.is_file() and os.access(wt_check_script, os.X_OK),
        "max_check_retries": int(builder_cfg.get("max_check_retries", 3)),
        "max_review_cycles": int(builder_cfg.get("max_review_cycles", 2)),
        "tasks": mapped_tasks,
        "completed_task_ids": completed_task_ids,
        "remaining_task_ids": remaining_task_ids,
        "branch_commits": branch_commits,
    }


def cleanup_worktree(
    *,
    issue_number: int,
    repo_dir: str = ".",
    worktree_dir: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Remove an isolated builder worktree without deleting the branch."""
    root = pathlib.Path(repo_dir).resolve()
    target_wt = (
        pathlib.Path(worktree_dir).expanduser().resolve()
        if worktree_dir
        else (root / ".factory" / "runs" / "worktrees" / f"issue-{issue_number}").resolve()
    )

    if not target_wt.exists():
        _run_git(["worktree", "prune"], root)
        return {
            "issue_number": issue_number,
            "worktree_dir": str(target_wt),
            "removed": False,
            "reason": "worktree_not_found",
        }

    cmd = ["worktree", "remove"]
    if force:
        cmd.append("--force")
    cmd.append(str(target_wt))

    res = _run_git(cmd, root)
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or "unknown error"
        raise RuntimeError(f"git worktree remove failed: {detail}")

    _run_git(["worktree", "prune"], root)
    return {
        "issue_number": issue_number,
        "worktree_dir": str(target_wt),
        "removed": True,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare or clean up an isolated git worktree for the software-factory builder skill."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    prep = sub.add_parser("prepare", help="Create or reuse an isolated worktree on factory/issue-<N>.")
    prep.add_argument("--issue", type=int, required=True, help="GitHub issue number.")
    prep.add_argument("--repo-dir", default=".", help="Path to the main git repository checkout (default: .).")
    prep.add_argument("--repo", default=None, help="GitHub repository in owner/repo format (auto-detected if omitted).")
    prep.add_argument("--branch", default=None, help="Target branch name (default: factory/issue-<N>).")
    prep.add_argument("--spec-file", default=None, help="Explicit path to spec-<N>.json.")
    prep.add_argument(
        "--worktree-dir",
        default=None,
        help="Explicit worktree directory (default: <repo>/.factory/runs/worktrees/issue-<N>).",
    )
    prep.add_argument(
        "--allow-create-branch",
        action="store_true",
        help="Create the branch from default_branch if it does not exist locally or on origin.",
    )
    prep.add_argument("--no-fetch", action="store_true", help="Skip git fetch origin before preparing worktree.")

    clean = sub.add_parser("cleanup", help="Remove an isolated builder worktree without deleting the branch.")
    clean.add_argument("--issue", type=int, required=True, help="GitHub issue number.")
    clean.add_argument("--repo-dir", default=".", help="Path to the main git repository checkout (default: .).")
    clean.add_argument("--worktree-dir", default=None, help="Explicit worktree directory.")
    clean.add_argument("--force", action="store_true", help="Force removal even if worktree has uncommitted files.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            result = prepare_worktree(
                issue_number=args.issue,
                repo_dir=args.repo_dir,
                repo=args.repo,
                branch=args.branch,
                spec_file=args.spec_file,
                worktree_dir=args.worktree_dir,
                allow_create_branch=args.allow_create_branch,
                no_fetch=args.no_fetch,
            )
        else:
            result = cleanup_worktree(
                issue_number=args.issue,
                repo_dir=args.repo_dir,
                worktree_dir=args.worktree_dir,
                force=args.force,
            )
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
