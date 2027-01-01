#!/usr/bin/env python3
"""Validator for `.factory/config.json`, `.factory/check.sh`, and `.gitignore`.

Uses only the Python standard library and `bash -n` for syntax validation.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
from typing import Any

SCHEMA_VERSION = "1.0"
VALID_ASSET_HOSTS = {"orphan_branch", "none", "custom_command"}
VALID_MERGE_METHODS = {"squash", "merge", "rebase"}


def _is_non_bool_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_str_list(
    value: Any,
    field: str,
    errors: list[str],
    *,
    allow_empty: bool = False,
) -> list[str]:
    if not isinstance(value, list):
        errors.append(f"`{field}` must be a list of strings.")
        return []
    if not allow_empty and not value:
        errors.append(f"`{field}` must be a non-empty list.")
        return []
    out: list[str] = []
    for idx, item in enumerate(value):
        if not _is_non_empty_str(item):
            errors.append(f"`{field}[{idx}]` must be a non-empty string.")
        else:
            out.append(item)
    return out


def validate_config(config: Any) -> list[str]:
    """Validate the `.factory/config.json` schema and return error messages."""
    errors: list[str] = []
    if not isinstance(config, dict):
        return ["`.factory/config.json` must be a JSON object."]

    if config.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"`schema_version` must be {SCHEMA_VERSION!r}.")

    # project
    project = config.get("project")
    if not isinstance(project, dict):
        errors.append("`project` must be an object.")
    else:
        if not _is_non_empty_str(project.get("name")):
            errors.append("`project.name` must be a non-empty string.")
        _check_str_list(project.get("stacks"), "project.stacks", errors, allow_empty=False)
        if not _is_non_empty_str(project.get("default_branch")):
            errors.append("`project.default_branch` must be a non-empty string.")
        _check_str_list(project.get("conventions"), "project.conventions", errors, allow_empty=True)

    # issue_tracker
    tracker = config.get("issue_tracker")
    if not isinstance(tracker, dict):
        errors.append("`issue_tracker` must be an object.")
    else:
        for field in ("default_label", "needs_info_label"):
            if not _is_non_empty_str(tracker.get(field)):
                errors.append(f"`issue_tracker.{field}` must be a non-empty string.")

    # checks
    checks = config.get("checks")
    if not isinstance(checks, dict):
        errors.append("`checks` must be an object.")
    else:
        script = checks.get("script")
        if not _is_non_empty_str(script):
            errors.append("`checks.script` must be a non-empty string.")
        elif pathlib.Path(script).is_absolute() or ".." in pathlib.PurePosixPath(script).parts:
            errors.append("`checks.script` must be a relative path inside the repository without '..'.")
        _check_str_list(checks.get("fast_steps"), "checks.fast_steps", errors, allow_empty=False)
        _check_str_list(checks.get("full_steps"), "checks.full_steps", errors, allow_empty=False)
        _check_str_list(checks.get("ci_only_skipped"), "checks.ci_only_skipped", errors, allow_empty=True)
        missing_tools = checks.get("missing_local_tools")
        if missing_tools is not None:
            if not isinstance(missing_tools, list):
                errors.append("`checks.missing_local_tools` must be a list of objects if provided.")
            else:
                for idx, item in enumerate(missing_tools):
                    prefix = f"checks.missing_local_tools[{idx}]"
                    if not isinstance(item, dict):
                        errors.append(f"`{prefix}` must be an object.")
                        continue
                    for field in ("tool", "ci_job", "install_hint"):
                        if not _is_non_empty_str(item.get(field)):
                            errors.append(f"`{prefix}.{field}` must be a non-empty string.")

    # reviews
    reviews = config.get("reviews")
    if not isinstance(reviews, dict):
        errors.append("`reviews` must be an object.")
    else:
        _check_str_list(reviews.get("always"), "reviews.always", errors, allow_empty=False)
        cond = reviews.get("conditional")
        if not isinstance(cond, list):
            errors.append("`reviews.conditional` must be a list.")
        else:
            for idx, item in enumerate(cond):
                prefix = f"reviews.conditional[{idx}]"
                if not isinstance(item, dict):
                    errors.append(f"`{prefix}` must be an object.")
                    continue
                if not _is_non_empty_str(item.get("reviewer")):
                    errors.append(f"`{prefix}.reviewer` must be a non-empty string.")
                _check_str_list(item.get("globs"), f"{prefix}.globs", errors, allow_empty=False)
        threshold = reviews.get("parallel_diff_line_threshold")
        if threshold is not None and (not _is_non_bool_int(threshold) or threshold < 1):
            errors.append("`reviews.parallel_diff_line_threshold` must be an integer >= 1 if provided.")

    # builder
    builder = config.get("builder")
    if not isinstance(builder, dict):
        errors.append("`builder` must be an object.")
    else:
        for field in ("max_check_retries", "max_review_cycles"):
            val = builder.get(field)
            if not _is_non_bool_int(val) or val < 1:
                errors.append(f"`builder.{field}` must be an integer >= 1.")

    # evidence
    evidence = config.get("evidence")
    if not isinstance(evidence, dict):
        errors.append("`evidence` must be an object.")
    else:
        host = evidence.get("asset_host")
        if not isinstance(host, str) or host not in VALID_ASSET_HOSTS:
            allowed = ", ".join(sorted(VALID_ASSET_HOSTS))
            errors.append(f"`evidence.asset_host` ({host!r}) must be one of: {allowed}.")
        elif host == "orphan_branch":
            if not _is_non_empty_str(evidence.get("asset_branch")):
                errors.append("`evidence.asset_branch` must be a non-empty string when asset_host is 'orphan_branch'.")
        elif host == "custom_command":
            if not _is_non_empty_str(evidence.get("custom_upload_command")):
                errors.append(
                    "`evidence.custom_upload_command` must be a non-empty string when asset_host is 'custom_command'."
                )
        prev = evidence.get("preview_command")
        if prev is not None and not isinstance(prev, str):
            errors.append("`evidence.preview_command` must be a string or null.")

    # approver
    approver = config.get("approver")
    if not isinstance(approver, dict):
        errors.append("`approver` must be an object.")
    else:
        if not isinstance(approver.get("auto_merge_enabled"), bool):
            errors.append("`approver.auto_merge_enabled` must be a boolean.")
        method = approver.get("merge_method")
        if not isinstance(method, str) or method not in VALID_MERGE_METHODS:
            allowed = ", ".join(sorted(VALID_MERGE_METHODS))
            errors.append(f"`approver.merge_method` ({method!r}) must be one of: {allowed}.")
        _check_str_list(approver.get("require_human_globs"), "approver.require_human_globs", errors, allow_empty=True)

    # optional extensions
    if "extensions" in config and config["extensions"] is not None and not isinstance(config["extensions"], dict):
        errors.append("`extensions` must be an object if provided.")

    return errors


def _validate_check_script(root: pathlib.Path, script_rel: str, errors: list[str]) -> None:
    script_path = (root / script_rel).resolve()
    try:
        script_path.relative_to(root)
    except ValueError:
        errors.append(f"`{script_rel}` resolves outside the repository root.")
        return

    if not script_path.is_file():
        errors.append(f"Check script not found: `{script_rel}`.")
        return

    if not os.access(script_path, os.X_OK):
        errors.append(f"Check script is not executable: `{script_rel}` (run chmod +x).")

    try:
        text = script_path.read_text(encoding="utf-8")
    except OSError as exc:
        errors.append(f"Failed to read `{script_rel}`: {exc}.")
        return

    first_line = text.splitlines()[0] if text.splitlines() else ""
    if not first_line.startswith("#!") or ("bash" not in first_line and "/sh" not in first_line and " sh" not in first_line):
        errors.append(f"`{script_rel}` must start with a bash or sh shebang.")

    if "--fast" not in text:
        errors.append(f"`{script_rel}` must support `--fast` mode.")
    if "--full" not in text:
        errors.append(f"`{script_rel}` must support `--full` mode.")

    syntax = subprocess.run(
        ["bash", "-n", str(script_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if syntax.returncode != 0:
        detail = syntax.stderr.strip() or syntax.stdout.strip() or "syntax error"
        errors.append(f"`bash -n {script_rel}` failed: {detail}")


def _validate_gitignore(root: pathlib.Path, errors: list[str]) -> None:
    gi_path = root / ".gitignore"
    if not gi_path.is_file():
        errors.append("`.gitignore` not found; add `.factory/runs/` to `.gitignore`.")
        return

    try:
        raw_lines = [ln.strip() for ln in gi_path.read_text(encoding="utf-8").splitlines()]
    except OSError as exc:
        errors.append(f"Failed to read `.gitignore`: {exc}.")
        return

    if not any(ln in {".factory/runs/", ".factory/runs"} for ln in raw_lines):
        errors.append("`.gitignore` must ignore `.factory/runs/` so ephemeral run artifacts are never committed.")

    ignores_whole = any(ln in {".factory/", ".factory"} for ln in raw_lines)
    if ignores_whole:
        has_negations = (
            "!.factory/config.json" in raw_lines and "!.factory/check.sh" in raw_lines
        )
        if not has_negations:
            errors.append(
                "`.gitignore` ignores all of `.factory/`; replace `.factory/` with `.factory/runs/` "
                "so `.factory/config.json` and `.factory/check.sh` stay tracked."
            )


def validate_setup(repo_dir: str, *, check_gitignore: bool = True) -> list[str]:
    """Validate `.factory/config.json`, its check script, and `.gitignore`."""
    root = pathlib.Path(repo_dir).resolve()
    config_path = root / ".factory" / "config.json"
    if not config_path.is_file():
        return [f"Missing configuration file: `{config_path.relative_to(root)}`."]

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"Failed to parse `.factory/config.json`: {exc}."]

    errors = validate_config(config)

    checks = config.get("checks") if isinstance(config, dict) else None
    script_rel = checks.get("script") if isinstance(checks, dict) else None
    if _is_non_empty_str(script_rel) and not pathlib.Path(script_rel).is_absolute() and ".." not in pathlib.PurePosixPath(script_rel).parts:
        _validate_check_script(root, script_rel, errors)

    if check_gitignore:
        _validate_gitignore(root, errors)

    return errors


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate software-factory .factory/config.json, .factory/check.sh, and .gitignore."
    )
    parser.add_argument(
        "--repo-dir",
        default=".",
        help="Target repository directory (default: .).",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text).",
    )
    parser.add_argument(
        "--skip-gitignore",
        action="store_true",
        help="Skip validating `.gitignore` for `.factory/runs/`.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    errors = validate_setup(args.repo_dir, check_gitignore=not args.skip_gitignore)

    if args.format == "json":
        print(json.dumps({"ok": not errors, "errors": errors}, indent=2, ensure_ascii=False))
        return 0 if not errors else 1

    if errors:
        print("validation failed:", file=sys.stderr)
        for err in errors:
            print(f"- {err}", file=sys.stderr)
        return 1

    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
