#!/usr/bin/env python3
"""Validator and renderer for standalone Review Verdicts and Worker Build Reports.

Validates:
- Review Verdict JSON v1.0 (emitted by `review-code`, `review-security`, `review-ui`, `review-ux`)
- Worker Build Report / Handoff Envelope v1.0 (`.factory/runs/build-report-<N>.json`),
  kept intentionally generic via `worker_type` so future non-builder workers can plug into `/approver`.

Uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import copy
import json
import pathlib
import re
import sys
from typing import Any

SCHEMA_VERSION = "1.0"
VALID_REVIEW_STATUSES = {"pass", "changes_requested"}
VALID_SEVERITIES = {"blocker", "warning", "nit"}
VALID_REPORT_STATUSES = {"ready_for_approval", "blocked"}
VALID_TASK_STATUSES = {"completed", "in_progress", "pending", "failed"}
VALID_ESCALATION_REASONS = {
    "check_retries_exhausted",
    "review_cycles_exhausted",
    "spec_or_env_blocked",
}
BACKTICK_RUN_RE = re.compile(r"`+")


def _is_non_bool_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _fence_for(text: str) -> str:
    runs = BACKTICK_RUN_RE.findall(text)
    max_run = max((len(r) for r in runs), default=0)
    return "`" * max(3, max_run + 1)


def _check_str_list(
    value: Any,
    field: str,
    errors: list[str],
    *,
    allow_empty: bool = True,
) -> list[str]:
    if not isinstance(value, list):
        errors.append(f"`{field}` must be a list of strings.")
        return []
    if not allow_empty and not value:
        errors.append(f"`{field}` must be a non-empty list.")
        return []
    out: list[str] = []
    for idx, item in enumerate(value):
        if not isinstance(item, str) or (not allow_empty and not item.strip()):
            errors.append(f"`{field}[{idx}]` must be a non-empty string.")
        else:
            out.append(item)
    return out


def _format_json_decode_error(raw_text: str, exc: json.JSONDecodeError, subcommand: str) -> str:
    lines = raw_text.splitlines()
    snippet = lines[exc.lineno - 1].strip() if 1 <= exc.lineno <= len(lines) else ""
    hint = f" Offending line: `{snippet[:120]}`." if snippet else ""
    return (
        f"Invalid JSON input at line {exc.lineno}, column {exc.colno}: {exc.msg}.{hint} "
        f"Hint: run `{subcommand} --example` to print a minimal valid JSON skeleton."
    )


def _read_json_input(path: str, *, subcommand: str = "build-report") -> Any:
    if path == "-":
        raw = sys.stdin.read()
    else:
        raw = pathlib.Path(path).read_text(encoding="utf-8")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(_format_json_decode_error(raw, exc, subcommand)) from exc


def normalize_build_report(raw: dict[str, Any]) -> dict[str, Any]:
    """Fill trivial derived defaults (`schema_version`, `issue_number`) before validation."""
    report = copy.deepcopy(raw)
    if "schema_version" not in report or report["schema_version"] is None:
        report["schema_version"] = SCHEMA_VERSION
    number = report.get("number")
    if (
        ("issue_number" not in report or not _is_non_empty_str(report.get("issue_number")))
        and _is_non_bool_int(number)
        and number > 0
    ):
        report["issue_number"] = f"#{number}"
    return report


def example_review_verdict() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "reviewer": "code",
        "status": "pass",
        "summary": "All requirements, tests, and conventions pass with zero blockers.",
        "checked_files": ["src/example.py", "tests/test_example.py"],
        "findings": [],
    }


def example_build_report() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "worker_type": "builder",
        "status": "ready_for_approval",
        "repository": "owner/repo",
        "number": 1,
        "issue_number": "#1",
        "pr_number": 10,
        "pr_url": "https://github.com/owner/repo/pull/10",
        "branch": "factory/issue-1",
        "base_branch": "main",
        "head_commit": "abc1234",
        "spec_path": ".factory/runs/spec-1.json",
        "changed_files": ["src/example.py", "tests/test_example.py"],
        "tasks": [
            {
                "id": "TASK-1",
                "title": "Add health check endpoint",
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
            "summary": "All fast and full checks passed.",
        },
        "reviews": {
            "cycles_run": 1,
            "max_review_cycles": 2,
            "selected": ["code", "security"],
            "skipped": ["ui", "ux"],
            "verdicts": [
                example_review_verdict(),
                {
                    "schema_version": SCHEMA_VERSION,
                    "reviewer": "security",
                    "status": "pass",
                    "summary": "No security blockers found.",
                    "checked_files": ["src/example.py"],
                    "findings": [],
                },
            ],
            "unresolved_blockers": 0,
        },
        "escalation": None,
    }


def validate_review_verdict(verdict: Any, *, prefix: str = "") -> list[str]:
    """Validate a standalone Review Verdict JSON v1.0 object."""
    errors: list[str] = []
    p = f"{prefix}." if prefix else ""

    if not isinstance(verdict, dict):
        return [f"`{prefix or 'verdict'}` must be a JSON object."]

    if verdict.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"`{p}schema_version` must be {SCHEMA_VERSION!r}.")

    if not _is_non_empty_str(verdict.get("reviewer")):
        errors.append(f"`{p}reviewer` must be a non-empty string.")

    status = verdict.get("status")
    if not isinstance(status, str) or status not in VALID_REVIEW_STATUSES:
        allowed = ", ".join(sorted(VALID_REVIEW_STATUSES))
        errors.append(f"`{p}status` ({status!r}) must be one of: {allowed}.")

    if not _is_non_empty_str(verdict.get("summary")):
        errors.append(f"`{p}summary` must be a non-empty string.")

    _check_str_list(verdict.get("checked_files"), f"{p}checked_files", errors, allow_empty=True)

    findings = verdict.get("findings")
    blocker_count = 0
    seen_ids: set[str] = set()
    if not isinstance(findings, list):
        errors.append(f"`{p}findings` must be a list.")
    else:
        for idx, item in enumerate(findings):
            fp = f"{p}findings[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"`{fp}` must be an object.")
                continue
            fid = item.get("id")
            if not _is_non_empty_str(fid):
                errors.append(f"`{fp}.id` must be a non-empty string.")
            elif fid in seen_ids:
                errors.append(f"Duplicate finding ID in `{p}findings`: {fid}.")
            else:
                seen_ids.add(fid)

            sev = item.get("severity")
            if not isinstance(sev, str) or sev not in VALID_SEVERITIES:
                allowed = ", ".join(sorted(VALID_SEVERITIES))
                errors.append(f"`{fp}.severity` ({sev!r}) must be one of: {allowed}.")
            elif sev == "blocker":
                blocker_count += 1

            for field in ("title", "evidence", "suggested_fix"):
                if not _is_non_empty_str(item.get(field)):
                    errors.append(f"`{fp}.{field}` must be a non-empty string.")

            file_val = item.get("file")
            if file_val is not None and not _is_non_empty_str(file_val):
                errors.append(f"`{fp}.file` must be a non-empty string or null.")

            line_val = item.get("line")
            if line_val is not None and (not _is_non_bool_int(line_val) or line_val < 1):
                errors.append(f"`{fp}.line` must be a positive integer or null.")

            _check_str_list(item.get("spec_refs"), f"{fp}.spec_refs", errors, allow_empty=True)

    if status == "changes_requested" and blocker_count == 0:
        errors.append(
            f"`{p}status` is 'changes_requested' but there are zero 'blocker' findings. "
            'Hint: set `"status": "pass"` if all findings are warning/nit, or raise a finding to `"severity": "blocker"`.'
        )
    if status == "pass" and blocker_count > 0:
        errors.append(
            f"`{p}status` is 'pass' but {blocker_count} 'blocker' finding(s) are present. "
            'Hint: set `"status": "changes_requested"`, or downgrade non-blocking items to `"warning"`/`"nit"`.'
        )

    return errors


def count_blockers(verdicts: list[dict[str, Any]]) -> int:
    total = 0
    for verdict in verdicts:
        findings = verdict.get("findings")
        if not isinstance(findings, list):
            continue
        for item in findings:
            if isinstance(item, dict) and item.get("severity") == "blocker":
                total += 1
    return total


def validate_build_report(report: Any) -> list[str]:
    """Validate a Worker Build Report / Handoff Envelope v1.0 object."""
    errors: list[str] = []
    if not isinstance(report, dict):
        return ["Build report must be a JSON object."]

    if report.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"`schema_version` must be {SCHEMA_VERSION!r}.")

    if not _is_non_empty_str(report.get("worker_type")):
        errors.append("`worker_type` must be a non-empty string (e.g. 'builder').")

    status = report.get("status")
    if not isinstance(status, str) or status not in VALID_REPORT_STATUSES:
        allowed = ", ".join(sorted(VALID_REPORT_STATUSES))
        errors.append(f"`status` ({status!r}) must be one of: {allowed}.")

    number = report.get("number")
    if not _is_non_bool_int(number) or number <= 0:
        errors.append("`number` must be a positive integer.")

    issue_number = report.get("issue_number")
    if not _is_non_empty_str(issue_number) or not issue_number.startswith("#"):
        errors.append("`issue_number` must be a non-empty string starting with '#'.")
    elif _is_non_bool_int(number) and issue_number != f"#{number}":
        errors.append(f"`issue_number` ({issue_number!r}) must match `#{number}`.")

    for field in ("repository", "branch", "base_branch", "spec_path"):
        if not _is_non_empty_str(report.get(field)):
            errors.append(f"`{field}` must be a non-empty string.")

    head_commit = report.get("head_commit")
    if head_commit is not None and not _is_non_empty_str(head_commit):
        errors.append("`head_commit` must be a non-empty string or null.")

    pr_number = report.get("pr_number")
    if pr_number is not None and (not _is_non_bool_int(pr_number) or pr_number <= 0):
        errors.append("`pr_number` must be a positive integer or null.")

    pr_url = report.get("pr_url")
    if pr_url is not None and not _is_non_empty_str(pr_url):
        errors.append("`pr_url` must be a non-empty string or null.")

    _check_str_list(report.get("changed_files"), "changed_files", errors, allow_empty=True)

    # tasks
    tasks = report.get("tasks")
    task_statuses: list[str] = []
    if not isinstance(tasks, list) or not tasks:
        errors.append("`tasks` must be a non-empty list.")
    else:
        seen_tasks: set[str] = set()
        for idx, task in enumerate(tasks):
            tp = f"tasks[{idx}]"
            if not isinstance(task, dict):
                errors.append(f"`{tp}` must be an object.")
                continue
            tid = task.get("id")
            if not _is_non_empty_str(tid):
                errors.append(f"`{tp}.id` must be a non-empty string.")
            elif tid in seen_tasks:
                errors.append(f"Duplicate task ID in `tasks`: {tid}.")
            else:
                seen_tasks.add(tid)
            if not _is_non_empty_str(task.get("title")):
                errors.append(f"`{tp}.title` must be a non-empty string.")
            tstatus = task.get("status")
            if not isinstance(tstatus, str) or tstatus not in VALID_TASK_STATUSES:
                allowed = ", ".join(sorted(VALID_TASK_STATUSES))
                errors.append(f"`{tp}.status` ({tstatus!r}) must be one of: {allowed}.")
            else:
                task_statuses.append(tstatus)
            commit = task.get("commit")
            if commit is not None and not _is_non_empty_str(commit):
                errors.append(f"`{tp}.commit` must be a non-empty string or null.")
            if not isinstance(task.get("tdd_verified"), bool):
                errors.append(f"`{tp}.tdd_verified` must be a boolean.")
            if not _is_non_empty_str(task.get("verification_command")):
                errors.append(f"`{tp}.verification_command` must be a non-empty string.")

    # checks
    checks = report.get("checks")
    last_full_passed = False
    if not isinstance(checks, dict):
        errors.append("`checks` must be an object.")
    else:
        if not _is_non_empty_str(checks.get("script")):
            errors.append("`checks.script` must be a non-empty string.")
        for field in ("fast_attempts", "full_attempts"):
            val = checks.get(field)
            if not _is_non_bool_int(val) or val < 0:
                errors.append(f"`checks.{field}` must be an integer >= 0.")
        max_retries = checks.get("max_check_retries")
        if not _is_non_bool_int(max_retries) or max_retries < 1:
            errors.append("`checks.max_check_retries` must be an integer >= 1.")
        lfp = checks.get("last_full_passed")
        if not isinstance(lfp, bool):
            errors.append("`checks.last_full_passed` must be a boolean.")
        else:
            last_full_passed = lfp
        if not _is_non_empty_str(checks.get("summary")):
            errors.append("`checks.summary` must be a non-empty string.")

    # reviews
    reviews = report.get("reviews")
    verdicts_by_reviewer: dict[str, dict[str, Any]] = {}
    selected_reviewers: list[str] = []
    actual_blockers = 0
    if not isinstance(reviews, dict):
        errors.append("`reviews` must be an object.")
    else:
        cycles = reviews.get("cycles_run")
        if not _is_non_bool_int(cycles) or cycles < 0:
            errors.append("`reviews.cycles_run` must be an integer >= 0.")
        max_cycles = reviews.get("max_review_cycles")
        if not _is_non_bool_int(max_cycles) or max_cycles < 1:
            errors.append("`reviews.max_review_cycles` must be an integer >= 1.")
        selected_reviewers = _check_str_list(reviews.get("selected"), "reviews.selected", errors, allow_empty=True)
        _check_str_list(reviews.get("skipped"), "reviews.skipped", errors, allow_empty=True)
        verdicts = reviews.get("verdicts")
        if not isinstance(verdicts, list):
            errors.append("`reviews.verdicts` must be a list.")
        else:
            for idx, verdict in enumerate(verdicts):
                v_errors = validate_review_verdict(verdict, prefix=f"reviews.verdicts[{idx}]")
                errors.extend(v_errors)
                if isinstance(verdict, dict) and _is_non_empty_str(verdict.get("reviewer")):
                    rname = verdict["reviewer"]
                    if rname in verdicts_by_reviewer:
                        errors.append(f"Duplicate review verdict for reviewer {rname!r}.")
                    verdicts_by_reviewer[rname] = verdict
            actual_blockers = count_blockers([v for v in verdicts if isinstance(v, dict)])

        declared_blockers = reviews.get("unresolved_blockers")
        if not _is_non_bool_int(declared_blockers) or declared_blockers < 0:
            errors.append("`reviews.unresolved_blockers` must be an integer >= 0.")
        elif isinstance(verdicts, list) and declared_blockers != actual_blockers:
            errors.append(
                f"`reviews.unresolved_blockers` ({declared_blockers}) must equal actual blocker finding count ({actual_blockers}). "
                f'Hint: set `"reviews.unresolved_blockers": {actual_blockers}`.'
            )

    # escalation
    escalation = report.get("escalation")
    if status == "ready_for_approval":
        if escalation is not None:
            errors.append(
                "`escalation` must be null when `status` is 'ready_for_approval'. "
                'Hint: set `"escalation": null` or change `"status"` to `"blocked"`.'
            )
        if any(ts != "completed" for ts in task_statuses):
            errors.append("All tasks must have status 'completed' when `status` is 'ready_for_approval'.")
        if not last_full_passed:
            errors.append("`checks.last_full_passed` must be true when `status` is 'ready_for_approval'.")
        for req_reviewer in selected_reviewers:
            verdict = verdicts_by_reviewer.get(req_reviewer)
            if verdict is None:
                errors.append(
                    f"Missing verdict for selected reviewer {req_reviewer!r} while status is 'ready_for_approval'. "
                    f"Hint: pass `--review .factory/runs/reviews/issue-<N>-{req_reviewer}.json`."
                )
            elif verdict.get("status") != "pass":
                errors.append(
                    f"Selected reviewer {req_reviewer!r} must have status 'pass' while status is 'ready_for_approval'."
                )
        if actual_blockers > 0:
            errors.append(
                f"`status` cannot be 'ready_for_approval' with {actual_blockers} unresolved blocker finding(s)."
            )
    elif status == "blocked":
        if not isinstance(escalation, dict):
            errors.append("`escalation` must be an object when `status` is 'blocked'.")
        else:
            reason = escalation.get("reason")
            if not isinstance(reason, str) or reason not in VALID_ESCALATION_REASONS:
                allowed = ", ".join(sorted(VALID_ESCALATION_REASONS))
                errors.append(f"`escalation.reason` ({reason!r}) must be one of: {allowed}.")
            for field in ("summary", "failed_stage", "suggested_human_action"):
                if not _is_non_empty_str(escalation.get(field)):
                    errors.append(f"`escalation.{field}` must be a non-empty string.")
            _check_str_list(
                escalation.get("blocking_items"),
                "escalation.blocking_items",
                errors,
                allow_empty=False,
            )
            if not isinstance(escalation.get("wip_pushed"), bool):
                errors.append("`escalation.wip_pushed` must be a boolean.")

    if "extensions" in report and report["extensions"] is not None and not isinstance(report["extensions"], dict):
        errors.append("`extensions` must be an object if provided.")

    return errors


def merge_review_verdicts(report: dict[str, Any], extra_verdicts: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a copy of `report` with extra verdicts merged/replaced by reviewer name."""
    merged = copy.deepcopy(report)
    if not isinstance(merged.get("reviews"), dict):
        merged["reviews"] = {}
    existing = merged["reviews"].get("verdicts")
    if not isinstance(existing, list):
        existing = []

    by_name: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for item in existing:
        if isinstance(item, dict) and _is_non_empty_str(item.get("reviewer")):
            name = item["reviewer"]
            if name not in by_name:
                order.append(name)
            by_name[name] = item
    for item in extra_verdicts:
        if isinstance(item, dict) and _is_non_empty_str(item.get("reviewer")):
            name = item["reviewer"]
            if name not in by_name:
                order.append(name)
            by_name[name] = item

    verdicts_list = [by_name[name] for name in order]
    merged["reviews"]["verdicts"] = verdicts_list
    merged["reviews"]["unresolved_blockers"] = count_blockers(verdicts_list)
    return merged


def render_build_report_markdown(report: dict[str, Any]) -> str:
    """Render a validated Build Report JSON object as a concise Markdown summary."""
    status_label = "Ready for Approval" if report["status"] == "ready_for_approval" else "Blocked"
    pr_text = (
        f"#{report['pr_number']}" if report.get("pr_number") else "None"
    )
    if report.get("pr_url") and report.get("pr_number"):
        pr_text = f"[#{report['pr_number']}]({report['pr_url']})"

    lines = [
        f"## Build Report — {report['issue_number']} ({status_label})",
        "",
        f"- **Worker:** `{report['worker_type']}`",
        f"- **Repository:** `{report['repository']}`",
        f"- **Branch:** `{report['branch']}` (base: `{report['base_branch']}`)",
        f"- **Head commit:** `{report.get('head_commit') or 'N/A'}`",
        f"- **PR:** {pr_text}",
        f"- **Changed files:** {len(report['changed_files'])}",
        "",
        "### Tasks",
        "",
        "| Task | Status | TDD | Commit | Title |",
        "|---|---|---|---|---|",
    ]
    for task in report["tasks"]:
        commit = f"`{task['commit']}`" if task.get("commit") else "—"
        tdd = "yes" if task["tdd_verified"] else "no"
        lines.append(
            f"| `{task['id']}` | `{task['status']}` | {tdd} | {commit} | {task['title']} |"
        )

    checks = report["checks"]
    lines.extend(
        [
            "",
            "### Checks",
            "",
            f"- **Script:** `{checks['script']}`",
            f"- **Attempts:** fast={checks['fast_attempts']}, full={checks['full_attempts']} (max retries: {checks['max_check_retries']})",
            f"- **Last full pass:** {'yes' if checks['last_full_passed'] else 'no'}",
            f"- **Summary:** {checks['summary']}",
        ]
    )

    reviews = report["reviews"]
    lines.extend(
        [
            "",
            "### Reviews",
            "",
            f"- **Cycles:** {reviews['cycles_run']} / {reviews['max_review_cycles']}",
            f"- **Selected:** {', '.join(reviews['selected']) if reviews['selected'] else 'None'}",
            f"- **Skipped:** {', '.join(reviews['skipped']) if reviews['skipped'] else 'None'}",
            f"- **Unresolved blockers:** {reviews['unresolved_blockers']}",
        ]
    )
    for verdict in reviews["verdicts"]:
        n_findings = len(verdict.get("findings") or [])
        lines.append(
            f"- **`{verdict['reviewer']}`:** `{verdict['status']}` ({n_findings} finding(s)) — {verdict['summary']}"
        )

    esc = report.get("escalation")
    if isinstance(esc, dict):
        lines.extend(
            [
                "",
                "### Escalation",
                "",
                f"- **Reason:** `{esc['reason']}`",
                f"- **Failed stage:** `{esc['failed_stage']}`",
                f"- **WIP pushed:** {'yes' if esc['wip_pushed'] else 'no'}",
                f"- **Summary:** {esc['summary']}",
                "- **Blocking items:**",
            ]
        )
        for item in esc["blocking_items"]:
            lines.append(f"  - {item}")
        lines.append(f"- **Suggested human action:** {esc['suggested_human_action']}")

    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate standalone Review Verdicts and Worker Build Reports."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    vr = sub.add_parser("validate-review", help="Validate a Review Verdict JSON v1.0 file.")
    vr.add_argument("--input", default="-", help="Path to review verdict JSON, or '-' for stdin.")
    vr.add_argument("--example", action="store_true", help="Print a minimal valid review verdict JSON skeleton and exit.")

    br = sub.add_parser("build-report", help="Validate and render a Build Report JSON v1.0 file.")
    br.add_argument("--input", default="-", help="Path to build report JSON, or '-' for stdin.")
    br.add_argument("--example", action="store_true", help="Print a minimal valid build report JSON skeleton and exit.")
    br.add_argument(
        "--review",
        action="append",
        default=[],
        help="Optional Review Verdict JSON file to validate and merge into reviews.verdicts (repeatable).",
    )
    br.add_argument("--out", default=None, help="Optional path to write canonical validated JSON.")
    br.add_argument("--format", choices=["json", "markdown"], default="json", help="Stdout format (default: json).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "validate-review":
            if args.example:
                print(json.dumps(example_review_verdict(), indent=2, ensure_ascii=False))
                return 0
            verdict = _read_json_input(args.input, subcommand="validate-review")
            errors = validate_review_verdict(verdict)
            if errors:
                for err in errors:
                    print(f"error: {err}", file=sys.stderr)
                return 1
            print(json.dumps(verdict, indent=2, ensure_ascii=False))
            return 0

        if args.example:
            print(json.dumps(example_build_report(), indent=2, ensure_ascii=False))
            return 0

        report = _read_json_input(args.input, subcommand="build-report")
        if not isinstance(report, dict):
            print("error: Build report must be a JSON object.", file=sys.stderr)
            return 1
        report = normalize_build_report(report)

        if args.review:
            extras: list[dict[str, Any]] = []
            review_errors: list[str] = []
            for rpath in args.review:
                verdict = _read_json_input(rpath, subcommand="validate-review")
                v_errs = validate_review_verdict(verdict, prefix=rpath)
                if v_errs:
                    review_errors.extend(v_errs)
                elif isinstance(verdict, dict):
                    extras.append(verdict)
            if review_errors:
                for err in review_errors:
                    print(f"error: {err}", file=sys.stderr)
                return 1
            report = merge_review_verdicts(report, extras)

        errors = validate_build_report(report)
        if errors:
            for err in errors:
                print(f"error: {err}", file=sys.stderr)
            return 1

        canonical = json.dumps(report, indent=2, ensure_ascii=False)
        if args.out:
            out_path = pathlib.Path(args.out).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(canonical + "\n", encoding="utf-8")

        if args.format == "markdown":
            print(render_build_report_markdown(report))
        else:
            print(canonical)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
