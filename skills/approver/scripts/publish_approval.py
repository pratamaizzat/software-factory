#!/usr/bin/env python3
"""Approval proof comment publisher, Draft -> Ready transition, slow-CI-safe auto-merge,
human-review labeling, and worktree cleanup helper for the software-factory /approver skill.

Uses only the Python standard library plus `git` and authenticated `gh` CLI.
Never polls or blocks on slow GitHub Actions CI jobs.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
from typing import Any, Callable

APPROVER_MARKER = "<!-- software-factory:approver:v1 -->"
DEFAULT_HUMAN_REVIEW_LABEL = "needs-human-review"
BACKTICK_RUN_RE = re.compile(r"`+")

_EVALUATE_PATH = pathlib.Path(__file__).resolve().parent / "evaluate_gate.py"


def _load_evaluate_gate():
    spec = importlib.util.spec_from_file_location("approver_evaluate_gate", _EVALUATE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load evaluate_gate from {_EVALUATE_PATH}.")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("approver_evaluate_gate", mod)
    spec.loader.exec_module(mod)
    return mod.evaluate_gate


def _fence_for(text: str) -> str:
    runs = BACKTICK_RUN_RE.findall(text)
    max_run = max((len(r) for r in runs), default=0)
    return "`" * max(3, max_run + 1)


CmdRunner = Callable[[list[str], str | None], subprocess.CompletedProcess[str]]


def _default_cmd_runner(args: list[str], stdin_data: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        input=stdin_data,
        capture_output=True,
        text=True,
        check=False,
    )


def _pair_before_after(assets: list[dict[str, Any]]) -> tuple[list[tuple[str, dict[str, Any], dict[str, Any]]], list[dict[str, Any]]]:
    befores: dict[str, dict[str, Any]] = {}
    afters: dict[str, dict[str, Any]] = {}
    others: list[dict[str, Any]] = []

    for asset in assets:
        if not isinstance(asset, dict) or not asset.get("url"):
            continue
        label = str(asset.get("label") or "").strip()
        lower = label.lower()
        if lower.startswith("before"):
            key = re.sub(r"^before[\s:_-]*", "", lower) or "default"
            befores[key] = asset
        elif lower.startswith("after"):
            key = re.sub(r"^after[\s:_-]*", "", lower) or "default"
            afters[key] = asset
        else:
            others.append(asset)

    pairs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for key in sorted(set(befores) | set(afters)):
        if key in befores and key in afters:
            pairs.append((key, befores[key], afters[key]))
        else:
            if key in befores:
                others.append(befores[key])
            if key in afters:
                others.append(afters[key])
    return pairs, others


def render_approval_comment(
    report: dict[str, Any],
    gate_result: dict[str, Any],
    *,
    spec: dict[str, Any] | None = None,
    evidence: dict[str, Any] | None = None,
    human_label: str = DEFAULT_HUMAN_REVIEW_LABEL,
) -> str:
    """Render the structured Markdown verification proof comment for the target PR."""
    gate = gate_result["gate"]
    method = gate_result["merge_method"]
    badge = (
        f"Auto-Merge Armed (`{method}`)"
        if gate == "auto_merge"
        else f"Ready for Human Review (`{human_label}`)"
    )

    lines = [
        APPROVER_MARKER,
        f"## Verification & Approval Gate — {report['issue_number']}",
        "",
        f"**Decision:** {badge}  ",
        f"**Worker:** `{report['worker_type']}` · **Branch:** `{report['branch']}` · **Head:** `{report.get('head_commit') or 'N/A'}`",
        "",
        "### Gate Rationale",
        "",
    ]
    for reason in gate_result["gate_reasons"]:
        lines.append(f"- {reason}")
    if gate == "auto_merge":
        lines.append(
            "- **CI handling:** Armed GitHub native auto-merge and exited immediately without polling long-running CI jobs. GitHub will merge once required status checks pass."
        )

    # Verification Proof
    ev = evidence or {}
    assets = ev.get("assets") if isinstance(ev.get("assets"), list) else []
    transcript = ev.get("transcript") if isinstance(ev.get("transcript"), str) else ""
    visual_note = ev.get("visual_note") if isinstance(ev.get("visual_note"), str) else ""
    ev_plan = gate_result.get("evidence_plan") or {}

    lines.extend(["", "### Verification Proof", ""])
    if visual_note.strip():
        lines.append(f"> {visual_note.strip()}")
        lines.append("")
    elif ev_plan.get("note"):
        lines.append(f"> {ev_plan['note']}")
        lines.append("")

    pairs, others = _pair_before_after(assets)
    if pairs:
        lines.extend(["| View | Before | After |", "|---|---|---|"])
        for key, before_a, after_a in pairs:
            view_label = "Main" if key == "default" else key
            lines.append(
                f"| {view_label} | ![{before_a['label']}]({before_a['url']}) | ![{after_a['label']}]({after_a['url']}) |"
            )
        lines.append("")
    for asset in others:
        lines.append(f"**{asset['label']}**")
        lines.append(f"![{asset['label']}]({asset['url']})")
        lines.append("")

    if transcript.strip():
        fence = _fence_for(transcript)
        lines.extend(["#### Verification Transcript", "", f"{fence}text", transcript.strip(), fence, ""])

    # Checks & Reviews Table
    checks = report["checks"]
    reviews = report["reviews"]
    ext = report.get("extensions") if isinstance(report.get("extensions"), dict) else {}
    review_mode = ext.get("review_mode")
    if review_mode == "combined":
        reviews_heading = "### Checks & Combined Reviews"
    elif review_mode == "parallel":
        reviews_heading = "### Checks & Parallel Reviews"
    else:
        reviews_heading = "### Checks & Reviews"
    lines.extend(
        [
            reviews_heading,
            "",
            "| Stage | Status | Details |",
            "|---|---|---|",
            (
                f"| `{checks['script']}` | `{'pass' if checks['last_full_passed'] else 'fail'}` | "
                f"fast={checks['fast_attempts']}, full={checks['full_attempts']} (cap {checks['max_check_retries']}) — {checks['summary']} |"
            ),
        ]
    )
    for verdict in reviews["verdicts"]:
        n_findings = len(verdict.get("findings") or [])
        lines.append(
            f"| `review-{verdict['reviewer']}` | `{verdict['status']}` | {n_findings} finding(s) — {verdict['summary']} |"
        )
    if reviews.get("skipped"):
        lines.append(
            f"| Conditional skipped | `skipped` | {', '.join(f'`review-{r}`' for r in reviews['skipped'])} (no matching files) |"
        )

    local_tool_gaps = gate_result.get("local_tool_gaps") or []
    if local_tool_gaps:
        lines.extend(["", "> **Local check gaps (not installed on this machine — still enforced by CI):**"])
        for gap in local_tool_gaps:
            if isinstance(gap, dict) and gap.get("tool"):
                lines.append(
                    f"> - `{gap['ci_job']}` skipped locally because `{gap['tool']}` is not installed (`{gap.get('install_hint', '')}`)."
                )

    # Tasks
    lines.extend(["", "### Completed Tasks", ""])
    for task in report["tasks"]:
        commit = f" (`{task['commit']}`)" if task.get("commit") else ""
        tdd = "TDD" if task["tdd_verified"] else "no-TDD"
        lines.append(f"- [x] **{task['id']}:** {task['title']}{commit} — {tdd}")

    # Optional Spec Traceability
    if isinstance(spec, dict):
        reqs = spec.get("requirements") if isinstance(spec.get("requirements"), dict) else {}
        fr_list = reqs.get("functional") if isinstance(reqs.get("functional"), list) else []
        ac_list = spec.get("acceptance_criteria") if isinstance(spec.get("acceptance_criteria"), list) else []
        if fr_list or ac_list:
            lines.extend(["", "<details>", "<summary>Spec Traceability</summary>", ""])
            for fr in fr_list:
                if isinstance(fr, dict) and fr.get("id"):
                    lines.append(f"- **{fr['id']}:** {fr.get('ears', '')}")
            for ac in ac_list:
                if isinstance(ac, dict) and ac.get("id"):
                    lines.append(
                        f"- **{ac['id']}:** Given {ac.get('given', '')}, When {ac.get('when', '')}, Then {ac.get('then', '')}"
                    )
            lines.extend(["", "</details>"])

    return "\n".join(lines).rstrip() + "\n"


def _resolve_open_pr_number(repo: str, branch: str, cmd_runner: CmdRunner) -> int | None:
    res = cmd_runner(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            repo,
            "--head",
            branch,
            "--state",
            "open",
            "--json",
            "number,url",
            "--limit",
            "1",
        ],
        None,
    )
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
        raise RuntimeError(f"gh pr list failed: {detail}")
    data = json.loads(res.stdout or "[]")
    if data and isinstance(data[0], dict) and isinstance(data[0].get("number"), int):
        return data[0]["number"]
    return None


def _apply_human_label(repo: str, pr_number: int, label: str, cmd_runner: CmdRunner) -> bool:
    # Best-effort label creation so missing labels do not break approval.
    cmd_runner(
        [
            "gh",
            "label",
            "create",
            label,
            "--repo",
            repo,
            "--color",
            "fbca04",
            "--description",
            "Requires human review before merge",
            "--force",
        ],
        None,
    )
    res = cmd_runner(
        ["gh", "pr", "edit", str(pr_number), "--repo", repo, "--add-label", label],
        None,
    )
    return res.returncode == 0


def _cleanup_worktree(repo_dir: pathlib.Path, worktree_dir: pathlib.Path, cmd_runner: CmdRunner) -> bool:
    if not worktree_dir.exists():
        cmd_runner(["git", "-C", str(repo_dir), "worktree", "prune"], None)
        return False
    res = cmd_runner(
        ["git", "-C", str(repo_dir), "worktree", "remove", "--force", str(worktree_dir)],
        None,
    )
    cmd_runner(["git", "-C", str(repo_dir), "worktree", "prune"], None)
    return res.returncode == 0


def publish_approval(
    report: dict[str, Any],
    gate_result: dict[str, Any],
    *,
    repo_dir: str = ".",
    repo: str | None = None,
    pr_number: int | None = None,
    spec: dict[str, Any] | None = None,
    evidence: dict[str, Any] | None = None,
    human_label: str | None = None,
    worktree_dir: str | None = None,
    keep_worktree: bool = False,
    dry_run: bool = False,
    cmd_runner: CmdRunner = _default_cmd_runner,
) -> dict[str, Any]:
    """Post proof comment, flip Draft -> Ready, arm auto-merge or label human review, and clean up worktree."""
    target_repo = repo or report["repository"]
    target_pr = pr_number if pr_number is not None else report.get("pr_number")
    label = human_label or gate_result.get("human_review_label") or DEFAULT_HUMAN_REVIEW_LABEL
    gate = gate_result["gate"]
    method = gate_result["merge_method"]

    comment_body = render_approval_comment(
        report,
        gate_result,
        spec=spec,
        evidence=evidence,
        human_label=label,
    )

    comment_posted = False
    marked_ready = False
    auto_merge_armed = False
    auto_merge_fallback = False
    label_applied = False
    worktree_cleaned = False
    warnings: list[str] = []

    root = pathlib.Path(repo_dir).expanduser().resolve()
    wt_path = (
        pathlib.Path(worktree_dir).expanduser().resolve()
        if worktree_dir
        else (root / ".factory" / "runs" / "worktrees" / f"issue-{report['number']}").resolve()
    )

    if not dry_run:
        if target_pr is None:
            target_pr = _resolve_open_pr_number(target_repo, report["branch"], cmd_runner)
        if target_pr is None:
            raise RuntimeError(
                f"No open PR found for branch `{report['branch']}` in `{target_repo}`."
            )

        c_res = cmd_runner(
            ["gh", "pr", "comment", str(target_pr), "--repo", target_repo, "--body-file", "-"],
            comment_body,
        )
        if c_res.returncode != 0:
            detail = c_res.stderr.strip() or c_res.stdout.strip() or f"exit code {c_res.returncode}"
            raise RuntimeError(f"gh pr comment failed: {detail}")
        comment_posted = True

        r_res = cmd_runner(["gh", "pr", "ready", str(target_pr), "--repo", target_repo], None)
        if r_res.returncode == 0 or "already marked ready" in (r_res.stderr + r_res.stdout).lower():
            marked_ready = True
        else:
            detail = r_res.stderr.strip() or r_res.stdout.strip() or f"exit code {r_res.returncode}"
            warnings.append(f"gh pr ready returned non-zero: {detail}")

        if gate == "auto_merge":
            m_res = cmd_runner(
                [
                    "gh",
                    "pr",
                    "merge",
                    str(target_pr),
                    "--repo",
                    target_repo,
                    "--auto",
                    f"--{method}",
                    "--delete-branch",
                ],
                None,
            )
            if m_res.returncode == 0:
                auto_merge_armed = True
            else:
                detail = m_res.stderr.strip() or m_res.stdout.strip() or f"exit code {m_res.returncode}"
                warnings.append(f"gh pr merge --auto failed; falling back to '{label}' label: {detail}")
                auto_merge_fallback = True
                label_applied = _apply_human_label(target_repo, target_pr, label, cmd_runner)
        else:
            label_applied = _apply_human_label(target_repo, target_pr, label, cmd_runner)
            if not label_applied:
                warnings.append(f"Failed to apply label '{label}' to PR #{target_pr}.")

        if not keep_worktree:
            worktree_cleaned = _cleanup_worktree(root, wt_path, cmd_runner)

    return {
        "issue_number": report["number"],
        "repository": target_repo,
        "branch": report["branch"],
        "pr_number": target_pr,
        "gate": gate,
        "merge_method": method,
        "human_review_label": label,
        "comment_posted": comment_posted,
        "marked_ready": marked_ready,
        "auto_merge_armed": auto_merge_armed,
        "auto_merge_fallback": auto_merge_fallback,
        "label_applied": label_applied,
        "worktree_dir": str(wt_path),
        "worktree_cleaned": worktree_cleaned,
        "local_tool_gaps": gate_result.get("local_tool_gaps") or [],
        "newly_available_tools": gate_result.get("newly_available_tools") or [],
        "dry_run": dry_run,
        "warnings": warnings,
        "comment_body": comment_body,
    }


def _load_json(path: str) -> dict[str, Any]:
    data = json.loads(pathlib.Path(path).expanduser().resolve().read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}.")
    return data


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Publish verification proof comment, mark PR ready, arm auto-merge or label human review, and clean up worktree."
    )
    parser.add_argument("--report", required=True, help="Path to build-report-<N>.json.")
    parser.add_argument("--gate-json", default=None, help="Optional precomputed evaluate_gate.py JSON file.")
    parser.add_argument("--config", default=None, help="Path to .factory/config.json.")
    parser.add_argument("--repo-dir", default=".", help="Repository directory (default: .).")
    parser.add_argument("--repo", default=None, help="GitHub repository override (owner/repo).")
    parser.add_argument("--pr", type=int, default=None, help="Target PR number override.")
    parser.add_argument("--spec", default=None, help="Optional spec-<N>.json path for traceability section.")
    parser.add_argument("--evidence-json", default=None, help="Optional JSON file with assets, transcript, and visual_note.")
    parser.add_argument("--human-label", default=None, help="Label applied for human review (default: needs-human-review).")
    parser.add_argument("--worktree", default=None, help="Optional worktree directory override.")
    parser.add_argument("--keep-worktree", action="store_true", help="Do not remove the local issue worktree.")
    parser.add_argument("--dry-run", action="store_true", help="Render comment and return JSON without calling gh or removing worktree.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        report = _load_json(args.report)
        if args.gate_json:
            gate_result = _load_json(args.gate_json)
        else:
            config_path = args.config or str(pathlib.Path(args.repo_dir).resolve() / ".factory" / "config.json")
            config = _load_json(config_path)
            evaluate_fn = _load_evaluate_gate()
            gate_result = evaluate_fn(report, config, repo_dir=args.repo_dir)

        spec = _load_json(args.spec) if args.spec else None
        evidence = _load_json(args.evidence_json) if args.evidence_json else None

        result = publish_approval(
            report,
            gate_result,
            repo_dir=args.repo_dir,
            repo=args.repo,
            pr_number=args.pr,
            spec=spec,
            evidence=evidence,
            human_label=args.human_label,
            worktree_dir=args.worktree,
            keep_worktree=args.keep_worktree,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
