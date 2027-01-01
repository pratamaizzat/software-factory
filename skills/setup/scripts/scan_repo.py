#!/usr/bin/env python3
"""Deterministic repository scanner for the software-factory /setup skill.

Uses only the Python standard library (plus optional `git` and `gh` CLI calls).
Inspects manifests, stacks, UI directories, CI workflows, custom guardrail scripts,
convention docs, installed local tools, existing `.factory/` state, and GitHub
auto-merge / branch protection settings.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse

SKIP_DIRS = {
    ".git",
    "node_modules",
    "target",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "__pycache__",
    ".venv",
    "venv",
    ".factory",
}

UI_EXTENSIONS = {".html", ".css", ".scss", ".tsx", ".jsx", ".vue", ".svelte"}
ROOT_MANIFESTS = [
    "Cargo.toml",
    "package.json",
    "tsconfig.json",
    "pyproject.toml",
    "setup.py",
    "requirements.txt",
    "go.mod",
    "pubspec.yaml",
    "Makefile",
    "Justfile",
    "Dockerfile",
    "clippy.toml",
    "rustfmt.toml",
    "deny.toml",
    ".cargo/mutants.toml",
    "tauri.conf.json",
    "src-tauri/tauri.conf.json",
]
CONVENTION_FILENAMES = {
    "AGENTS.md",
    "CLAUDE.md",
    "ARCHITECTURE.md",
    "GLOSSARY.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
}
LOCAL_TOOLS = [
    "git",
    "gh",
    "bash",
    "make",
    "just",
    "docker",
    "cargo",
    "rustfmt",
    "cargo-clippy",
    "cargo-nextest",
    "cargo-deny",
    "cargo-machete",
    "cargo-llvm-cov",
    "cargo-mutants",
    "cargo-audit",
    "node",
    "npm",
    "pnpm",
    "yarn",
    "bun",
    "stryker",
    "python3",
    "pytest",
    "ruff",
    "mypy",
    "mutmut",
    "diff-cover",
    "go",
    "golangci-lint",
    "flutter",
    "dart",
    "semgrep",
    "trivy",
]
VISUAL_CAPTURE_BINARIES = [
    "playwright",
    "chromium",
    "chromium-browser",
    "google-chrome",
    "chrome",
    "shot-scraper",
    "ffmpeg",
    "screencapture",
    "magick",
    "import",
]
REPO_LOCAL_CAPTURE_BINS = ("playwright", "cypress", "puppeteer")
MACOS_CHROME_PATH = pathlib.Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

SCP_SSH_RE = re.compile(r"^(?:[^@\s]+@)?[^:\s]+:([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
RUN_LINE_RE = re.compile(r"^\s*(?:-\s*)?run:\s*(.+)$")


def _run_cmd(args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False)


def _parse_owner_repo(raw: str) -> str | None:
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


def _detect_visual_capture_paths(root: pathlib.Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for tool in VISUAL_CAPTURE_BINARIES:
        resolved = shutil.which(tool)
        if resolved:
            found[tool] = resolved
    local_bin = root / "node_modules" / ".bin"
    for tool in REPO_LOCAL_CAPTURE_BINS:
        candidate = local_bin / tool
        if candidate.is_file() and os.access(candidate, os.X_OK):
            found[tool] = str(candidate)
    if "google-chrome" not in found and MACOS_CHROME_PATH.is_file():
        found["google-chrome"] = str(MACOS_CHROME_PATH)
    return {k: found[k] for k in sorted(found)}


def _detect_visual_capture_tools(root: pathlib.Path) -> list[str]:
    return sorted(_detect_visual_capture_paths(root).keys())


def _detect_git_info(root: pathlib.Path) -> dict[str, Any]:
    origin_res = _run_cmd(["git", "-C", str(root), "remote", "get-url", "origin"])
    origin_url = origin_res.stdout.strip() if origin_res.returncode == 0 else None
    repository = _parse_owner_repo(origin_url) if origin_url else None

    default_branch: str | None = None
    sym_res = _run_cmd(["git", "-C", str(root), "symbolic-ref", "refs/remotes/origin/HEAD"])
    if sym_res.returncode == 0 and sym_res.stdout.strip():
        ref = sym_res.stdout.strip()
        prefix = "refs/remotes/origin/"
        default_branch = ref[len(prefix) :] if ref.startswith(prefix) else ref.rsplit("/", 1)[-1]
    if not default_branch:
        head_res = _run_cmd(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"])
        if head_res.returncode == 0 and head_res.stdout.strip() and head_res.stdout.strip() != "HEAD":
            default_branch = head_res.stdout.strip()
    if not default_branch:
        default_branch = "main"

    commit_res = _run_cmd(["git", "-C", str(root), "rev-parse", "--short", "HEAD"])
    head_commit = commit_res.stdout.strip() if commit_res.returncode == 0 else None

    return {
        "origin_url": origin_url,
        "repository": repository,
        "default_branch": default_branch,
        "head_commit": head_commit,
    }


def _extract_workflow_runs(wf_path: pathlib.Path) -> list[str]:
    runs: list[str] = []
    try:
        lines = wf_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return runs

    in_block = False
    block_indent = 0
    for line in lines:
        if in_block:
            stripped = line.strip()
            current_indent = len(line) - len(line.lstrip(" "))
            if not stripped:
                continue
            if current_indent > block_indent:
                if not stripped.startswith("#"):
                    runs.append(stripped)
                continue
            in_block = False

        match = RUN_LINE_RE.match(line)
        if not match:
            continue
        cmd = match.group(1).strip()
        if cmd in {"|", "|-", "|+", ">", ">-", ">+"}:
            in_block = True
            block_indent = len(line) - len(line.lstrip(" "))
        elif cmd and not cmd.startswith("#"):
            runs.append(cmd)
    return runs


def _inspect_package_json(root: pathlib.Path) -> tuple[dict[str, str], set[str]]:
    pkg_path = root / "package.json"
    scripts: dict[str, str] = {}
    extra_stacks: set[str] = set()
    if not pkg_path.is_file():
        return scripts, extra_stacks
    try:
        data = json.loads(pkg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return scripts, extra_stacks
    if not isinstance(data, dict):
        return scripts, extra_stacks

    raw_scripts = data.get("scripts")
    if isinstance(raw_scripts, dict):
        scripts = {str(k): str(v) for k, v in raw_scripts.items()}

    deps: set[str] = set()
    for section in ("dependencies", "devDependencies", "peerDependencies"):
        sec = data.get(section)
        if isinstance(sec, dict):
            deps.update(str(k).lower() for k in sec.keys())
    if "electron" in deps:
        extra_stacks.add("desktop")
    if "react-native" in deps or "expo" in deps:
        extra_stacks.add("mobile")
    return scripts, extra_stacks


def _inspect_github_settings(repository: str | None, default_branch: str) -> dict[str, Any]:
    if not repository or "/" not in repository:
        return {"checked": False, "reason": "no_github_repository_detected"}

    repo_res = _run_cmd(["gh", "api", f"repos/{repository}"])
    if repo_res.returncode != 0:
        detail = repo_res.stderr.strip() or repo_res.stdout.strip() or "gh api failed"
        return {"checked": False, "reason": detail}

    try:
        repo_data = json.loads(repo_res.stdout)
    except json.JSONDecodeError as exc:
        return {"checked": False, "reason": f"invalid_json: {exc}"}

    effective_branch = repo_data.get("default_branch") or default_branch
    result: dict[str, Any] = {
        "checked": True,
        "allow_auto_merge": bool(repo_data.get("allow_auto_merge", False)),
        "delete_branch_on_merge": bool(repo_data.get("delete_branch_on_merge", False)),
        "default_branch": effective_branch,
        "private": bool(repo_data.get("private", False)),
        "branch_protection_enabled": False,
        "required_status_checks": [],
    }

    prot_res = _run_cmd(["gh", "api", f"repos/{repository}/branches/{effective_branch}/protection"])
    if prot_res.returncode == 0:
        try:
            prot = json.loads(prot_res.stdout)
        except json.JSONDecodeError:
            prot = None
        if isinstance(prot, dict):
            result["branch_protection_enabled"] = True
            rsc = prot.get("required_status_checks")
            if isinstance(rsc, dict):
                contexts = rsc.get("contexts") or []
                checks = rsc.get("checks") or []
                names: list[str] = [str(c) for c in contexts if c]
                for item in checks:
                    if isinstance(item, dict) and item.get("context"):
                        name = str(item["context"])
                        if name not in names:
                            names.append(name)
                result["required_status_checks"] = names
    return result


def _inspect_existing_setup(root: pathlib.Path) -> dict[str, Any]:
    gitignore_path = root / ".gitignore"
    ignores_runs = False
    ignores_whole = False
    if gitignore_path.is_file():
        try:
            raw_lines = [ln.strip() for ln in gitignore_path.read_text(encoding="utf-8").splitlines()]
        except OSError:
            raw_lines = []
        ignores_runs = any(ln in {".factory/runs/", ".factory/runs"} for ln in raw_lines)
        ignores_whole = any(ln in {".factory/", ".factory"} for ln in raw_lines)
    return {
        "has_config_json": (root / ".factory" / "config.json").is_file(),
        "has_check_sh": (root / ".factory" / "check.sh").is_file(),
        "gitignore_exists": gitignore_path.is_file(),
        "gitignore_ignores_factory_runs": ignores_runs,
        "gitignore_ignores_whole_factory": ignores_whole,
    }


def scan_repository(repo_dir: str, *, include_github: bool = True) -> dict[str, Any]:
    """Scan a repository directory and return a structured setup profile."""
    root = pathlib.Path(repo_dir).resolve()
    if not root.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_dir!r}")

    git_info = _detect_git_info(root)
    manifests = [rel for rel in ROOT_MANIFESTS if (root / rel).is_file()]

    stacks: set[str] = set()
    if "Cargo.toml" in manifests:
        stacks.add("rust")
    if "package.json" in manifests:
        stacks.add("node")
    if "tsconfig.json" in manifests:
        stacks.add("typescript")
    if "tauri.conf.json" in manifests or "src-tauri/tauri.conf.json" in manifests:
        stacks.add("desktop")
    if any(m in manifests for m in ("pyproject.toml", "setup.py", "requirements.txt")):
        stacks.add("python")
    if "go.mod" in manifests:
        stacks.add("go")
    if "pubspec.yaml" in manifests:
        stacks.update({"flutter", "mobile"})

    package_scripts, pkg_extra_stacks = _inspect_package_json(root)
    stacks.update(pkg_extra_stacks)

    ui_dirs: set[str] = set()
    conventions: set[str] = set()
    custom_scripts: set[str] = set()
    has_python_source = False

    for current_root, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        rel_dir = pathlib.Path(current_root).relative_to(root)
        depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)

        for fname in sorted(files):
            rel_path = fname if str(rel_dir) == "." else (rel_dir / fname).as_posix()
            suffix = pathlib.Path(fname).suffix.lower()

            if suffix == ".py" and not rel_path.startswith((".github/", ".factory/")):
                has_python_source = True

            if suffix in UI_EXTENSIONS:
                parent_str = rel_dir.as_posix()
                ui_dirs.add("**" if parent_str == "." else f"{parent_str}/**")
            elif suffix == ".dart" and "lib" in rel_dir.parts:
                ui_dirs.add(f"{rel_dir.as_posix()}/**")

            if fname in CONVENTION_FILENAMES and depth <= 3:
                conventions.add(rel_path)

            if (rel_path.startswith("docs/adr/") or rel_path.startswith(".agents/adr/")) and suffix == ".md":
                conventions.add(rel_path)

            if rel_path.startswith(".github/scripts/") or rel_path.startswith("scripts/"):
                custom_scripts.add(rel_path)

    ci_workflows: list[dict[str, Any]] = []
    wf_dir = root / ".github" / "workflows"
    if wf_dir.is_dir():
        for wf_file in sorted(wf_dir.iterdir()):
            if wf_file.is_file() and wf_file.suffix.lower() in {".yml", ".yaml"}:
                ci_workflows.append(
                    {
                        "path": wf_file.relative_to(root).as_posix(),
                        "run_commands": _extract_workflow_runs(wf_file),
                    }
                )

    if not stacks and has_python_source:
        stacks.add("python")

    available_tools_set = {tool for tool in LOCAL_TOOLS if shutil.which(tool)}
    local_stryker = root / "node_modules" / ".bin" / "stryker"
    if local_stryker.is_file() and os.access(local_stryker, os.X_OK):
        available_tools_set.add("stryker")
    available_tools = sorted(available_tools_set)
    visual_capture_paths = _detect_visual_capture_paths(root)
    visual_capture_tools = sorted(visual_capture_paths.keys())
    detected_ui_globs = sorted(ui_dirs)
    github_info = (
        _inspect_github_settings(git_info["repository"], git_info["default_branch"])
        if include_github
        else {"checked": False, "reason": "skipped_by_flag"}
    )

    return {
        "repo_dir": str(root),
        "project_name": root.name,
        "git": git_info,
        "manifests": manifests,
        "stacks": sorted(stacks),
        "package_scripts": package_scripts,
        "has_ui": bool(detected_ui_globs),
        "detected_ui_globs": detected_ui_globs,
        "ci_workflows": ci_workflows,
        "custom_scripts": sorted(custom_scripts),
        "conventions": sorted(conventions),
        "available_tools": available_tools,
        "visual_capture_tools": visual_capture_tools,
        "visual_capture_paths": visual_capture_paths,
        "existing_setup": _inspect_existing_setup(root),
        "github": github_info,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scan a repository to gather facts for generating .factory/config.json and .factory/check.sh."
    )
    parser.add_argument(
        "--repo-dir",
        default=".",
        help="Target repository directory (default: .).",
    )
    parser.add_argument(
        "--skip-github",
        action="store_true",
        help="Skip querying GitHub API for auto-merge and branch protection settings.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        profile = scan_repository(args.repo_dir, include_github=not args.skip_github)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(profile, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
