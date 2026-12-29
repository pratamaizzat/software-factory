#!/usr/bin/env python3
"""Evidence asset uploader for the software-factory /approver skill.

Supports three `evidence.asset_host` modes from `.factory/config.json`:
- `orphan_branch` (default for UI repos): commits screenshots/GIFs into an orphan branch
  (e.g. `factory-assets`) under `pr-<N>/<commit-short>/` using an isolated temp worktree
  and returns embeddable GitHub `?raw=true` URLs (works on both public and private repos).
- `custom_command`: runs `evidence.custom_upload_command` with shell-escaped placeholders
  (`{file}`, `{pr}`, `{commit}`, `{label}`) and captures the uploaded URL from stdout.
- `none`: skips uploading and returns an empty asset list.

Uses only the Python standard library plus `git`.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Any
from urllib.parse import urlparse

SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
SCP_SSH_RE = re.compile(r"^(?:[^@\s]+@)?[^:\s]+:([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")


def _run_git(args: list[str], cwd: str | pathlib.Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _parse_github_repo(raw: str) -> str | None:
    spec = raw.strip()
    if not spec:
        return None
    if "://" in spec:
        parts = [p for p in urlparse(spec).path.split("/") if p]
        if len(parts) >= 2:
            repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
            return f"{parts[0]}/{repo}"
        return None
    m = SCP_SSH_RE.match(spec)
    if m and ":" in spec:
        repo = m.group(2)[:-4] if m.group(2).endswith(".git") else m.group(2)
        return f"{m.group(1)}/{repo}"
    return None


def _detect_repo(root: pathlib.Path, override: str | None) -> str | None:
    if override:
        return override.strip()
    res = _run_git(["remote", "get-url", "origin"], root)
    if res.returncode != 0:
        return None
    return _parse_github_repo(res.stdout)


def _safe_filename(name: str) -> str:
    cleaned = SAFE_NAME_RE.sub("-", name).strip("-")
    return cleaned or "asset.bin"


def _parse_asset_spec(raw: str) -> tuple[str, pathlib.Path]:
    if "=" in raw:
        label, path_str = raw.split("=", 1)
        label = label.strip()
        path = pathlib.Path(path_str.strip()).expanduser().resolve()
        if not label:
            label = path.stem
    else:
        path = pathlib.Path(raw.strip()).expanduser().resolve()
        label = path.stem
    if not path.is_file():
        raise FileNotFoundError(f"Evidence asset not found: {path}")
    return label, path


def _build_raw_github_url(repo: str | None, branch: str, repo_path: str) -> str:
    if repo:
        return f"https://github.com/{repo}/blob/{branch}/{repo_path}?raw=true"
    return f"{branch}:{repo_path}"


def _upload_orphan_branch(
    root: pathlib.Path,
    repo: str | None,
    asset_branch: str,
    pr_number: int,
    commit_sha: str,
    assets: list[tuple[str, pathlib.Path]],
    *,
    no_push: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    rel_dir = pathlib.PurePosixPath(f"pr-{pr_number}") / _safe_filename(commit_sha)
    planned: list[dict[str, str]] = []
    for label, local_path in assets:
        safe_name = _safe_filename(local_path.name)
        repo_path = (rel_dir / safe_name).as_posix()
        url = _build_raw_github_url(repo, asset_branch, repo_path)
        planned.append(
            {
                "label": label,
                "local_path": str(local_path),
                "repo_path": repo_path,
                "url": url,
                "markdown": f"![{label}]({url})",
            }
        )

    if dry_run or not planned:
        return {
            "asset_host": "orphan_branch",
            "asset_branch": asset_branch,
            "skipped": not bool(planned),
            "pushed": False,
            "dry_run": dry_run,
            "assets": planned,
        }

    has_origin = _run_git(["remote", "get-url", "origin"], root).returncode == 0
    if has_origin and not no_push:
        _run_git(["fetch", "origin", asset_branch], root)

    local_ref = f"refs/heads/{asset_branch}"
    remote_ref = f"refs/remotes/origin/{asset_branch}"
    has_local = _run_git(["rev-parse", "--verify", local_ref], root).returncode == 0
    has_remote = _run_git(["rev-parse", "--verify", remote_ref], root).returncode == 0

    pushed = False
    with tempfile.TemporaryDirectory(prefix="sf-assets-wt-") as tmp_wt:
        wt_path = pathlib.Path(tmp_wt)
        if has_local:
            add_res = _run_git(["worktree", "add", str(wt_path), asset_branch], root)
        elif has_remote:
            add_res = _run_git(
                ["worktree", "add", "-b", asset_branch, "--track", str(wt_path), f"origin/{asset_branch}"],
                root,
            )
        else:
            # Compatible orphan branch creation across all git versions
            add_res = _run_git(["worktree", "add", "--detach", str(wt_path)], root)
            if add_res.returncode == 0:
                orph_res = _run_git(["checkout", "--orphan", asset_branch], wt_path)
                if orph_res.returncode != 0:
                    detail = orph_res.stderr.strip() or orph_res.stdout.strip() or "unknown error"
                    raise RuntimeError(f"git checkout --orphan failed: {detail}")
                _run_git(["rm", "-rf", "--ignore-unmatch", "."], wt_path)
                _run_git(["clean", "-fd"], wt_path)

        if add_res.returncode != 0:
            detail = add_res.stderr.strip() or add_res.stdout.strip() or "unknown error"
            raise RuntimeError(f"git worktree add for assets branch failed: {detail}")

        try:
            for item in planned:
                dest = wt_path / item["repo_path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item["local_path"], dest)

            stage_res = _run_git(["add", "-A"], wt_path)
            if stage_res.returncode != 0:
                detail = stage_res.stderr.strip() or stage_res.stdout.strip() or "unknown error"
                raise RuntimeError(f"git add assets failed: {detail}")

            diff_res = _run_git(["diff", "--cached", "--quiet"], wt_path)
            if diff_res.returncode != 0:
                msg = f"chore(factory-assets): add evidence for PR #{pr_number} ({commit_sha})"
                commit_res = _run_git(["commit", "-m", msg], wt_path)
                if commit_res.returncode != 0:
                    detail = commit_res.stderr.strip() or commit_res.stdout.strip() or "unknown error"
                    raise RuntimeError(f"git commit assets failed: {detail}")

            if has_origin and not no_push:
                push_res = _run_git(["push", "-u", "origin", asset_branch], wt_path)
                if push_res.returncode != 0:
                    detail = push_res.stderr.strip() or push_res.stdout.strip() or "unknown error"
                    raise RuntimeError(f"git push {asset_branch} failed: {detail}")
                pushed = True
        finally:
            _run_git(["worktree", "remove", "--force", str(wt_path)], root)
            _run_git(["worktree", "prune"], root)

    return {
        "asset_host": "orphan_branch",
        "asset_branch": asset_branch,
        "skipped": False,
        "pushed": pushed,
        "dry_run": False,
        "assets": planned,
    }


def _upload_custom_command(
    template: str,
    pr_number: int,
    commit_sha: str,
    assets: list[tuple[str, pathlib.Path]],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    uploaded: list[dict[str, str]] = []
    for label, local_path in assets:
        cmd = template.format(
            file=shlex.quote(str(local_path)),
            pr=shlex.quote(str(pr_number)),
            commit=shlex.quote(commit_sha),
            label=shlex.quote(label),
        )
        if dry_run:
            uploaded.append(
                {
                    "label": label,
                    "local_path": str(local_path),
                    "repo_path": "",
                    "url": "",
                    "command": cmd,
                    "markdown": "",
                }
            )
            continue
        res = subprocess.run(cmd, shell=True, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            detail = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
            raise RuntimeError(f"custom_upload_command failed for {label!r}: {detail}")
        url = res.stdout.strip().splitlines()[-1].strip() if res.stdout.strip() else ""
        if not url:
            raise RuntimeError(f"custom_upload_command returned no URL on stdout for {label!r}.")
        uploaded.append(
            {
                "label": label,
                "local_path": str(local_path),
                "repo_path": "",
                "url": url,
                "markdown": f"![{label}]({url})",
            }
        )

    return {
        "asset_host": "custom_command",
        "asset_branch": None,
        "skipped": False,
        "pushed": not dry_run and bool(uploaded),
        "dry_run": dry_run,
        "assets": uploaded,
    }


def upload_evidence(
    config: dict[str, Any],
    *,
    repo_dir: str = ".",
    repo: str | None = None,
    pr_number: int,
    commit_sha: str | None = None,
    asset_specs: list[str],
    no_push: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Upload visual evidence assets according to `.factory/config.json` `evidence.asset_host`."""
    evidence_cfg = config.get("evidence") if isinstance(config.get("evidence"), dict) else {}
    asset_host = str(evidence_cfg.get("asset_host") or "none")

    if asset_host == "none":
        return {
            "asset_host": "none",
            "asset_branch": None,
            "skipped": True,
            "pushed": False,
            "dry_run": dry_run,
            "assets": [],
        }

    root = pathlib.Path(repo_dir).expanduser().resolve()
    parsed_assets = [_parse_asset_spec(spec) for spec in asset_specs]

    if not parsed_assets:
        return {
            "asset_host": asset_host,
            "asset_branch": evidence_cfg.get("asset_branch"),
            "skipped": True,
            "pushed": False,
            "dry_run": dry_run,
            "assets": [],
        }

    sha = commit_sha
    if not sha:
        sha_res = _run_git(["rev-parse", "--short", "HEAD"], root)
        sha = sha_res.stdout.strip() if sha_res.returncode == 0 and sha_res.stdout.strip() else "head"

    if asset_host == "orphan_branch":
        branch = str(evidence_cfg.get("asset_branch") or "factory-assets")
        repo_slug = _detect_repo(root, repo)
        return _upload_orphan_branch(
            root,
            repo_slug,
            branch,
            pr_number,
            sha,
            parsed_assets,
            no_push=no_push,
            dry_run=dry_run,
        )

    if asset_host == "custom_command":
        template = evidence_cfg.get("custom_upload_command")
        if not isinstance(template, str) or not template.strip():
            raise ValueError("evidence.custom_upload_command must be configured when asset_host is 'custom_command'.")
        return _upload_custom_command(template.strip(), pr_number, sha, parsed_assets, dry_run=dry_run)

    raise ValueError(f"Unsupported evidence.asset_host: {asset_host!r}.")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Upload visual evidence assets according to .factory/config.json."
    )
    parser.add_argument("--config", default=None, help="Path to .factory/config.json.")
    parser.add_argument("--repo-dir", default=".", help="Repository directory (default: .).")
    parser.add_argument("--repo", default=None, help="GitHub repository override (owner/repo).")
    parser.add_argument("--pr", type=int, required=True, help="Pull request number.")
    parser.add_argument("--commit", default=None, help="Short commit SHA (defaults to HEAD).")
    parser.add_argument(
        "--asset",
        action="append",
        default=[],
        help="Evidence asset as 'label=path' or 'path' (repeatable).",
    )
    parser.add_argument("--no-push", action="store_true", help="Commit to local orphan branch without pushing.")
    parser.add_argument("--dry-run", action="store_true", help="Compute target URLs without committing or pushing.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        config_path = args.config or str(pathlib.Path(args.repo_dir).resolve() / ".factory" / "config.json")
        config = json.loads(pathlib.Path(config_path).expanduser().resolve().read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise ValueError(f"Expected JSON object in {config_path}.")
        result = upload_evidence(
            config,
            repo_dir=args.repo_dir,
            repo=args.repo,
            pr_number=args.pr,
            commit_sha=args.commit,
            asset_specs=args.asset,
            no_push=args.no_push,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
