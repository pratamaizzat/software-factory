"""Unit tests for skills/setup/scripts/scan_repo.py and validate_setup.py."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

SETUP_SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "skills" / "setup" / "scripts"
SCAN_PATH = SETUP_SCRIPTS / "scan_repo.py"
VAL_PATH = SETUP_SCRIPTS / "validate_setup.py"

_scan_spec = importlib.util.spec_from_file_location("scan_repo", SCAN_PATH)
assert _scan_spec and _scan_spec.loader
scan_repo = importlib.util.module_from_spec(_scan_spec)
_scan_spec.loader.exec_module(scan_repo)

_val_spec = importlib.util.spec_from_file_location("validate_setup", VAL_PATH)
assert _val_spec and _val_spec.loader
validate_setup = importlib.util.module_from_spec(_val_spec)
_val_spec.loader.exec_module(validate_setup)


def _valid_config() -> dict:
    return {
        "schema_version": "1.0",
        "project": {
            "name": "demo",
            "stacks": ["rust", "web-ui"],
            "default_branch": "main",
            "conventions": ["AGENTS.md"],
        },
        "issue_tracker": {
            "default_label": "factory",
            "needs_info_label": "needs-info",
        },
        "checks": {
            "script": ".factory/check.sh",
            "fast_steps": ["fmt", "clippy"],
            "full_steps": ["fmt", "clippy", "test"],
            "ci_only_skipped": ["mutants-shard"],
        },
        "reviews": {
            "always": ["code", "security"],
            "conditional": [
                {"reviewer": "ui", "globs": ["crates/web/assets/**"]},
                {"reviewer": "ux", "globs": ["crates/web/assets/**"]},
            ],
        },
        "builder": {
            "max_check_retries": 3,
            "max_review_cycles": 2,
        },
        "evidence": {
            "asset_host": "orphan_branch",
            "asset_branch": "factory-assets",
            "preview_command": None,
        },
        "approver": {
            "auto_merge_enabled": False,
            "merge_method": "squash",
            "require_human_globs": [".github/workflows/**"],
        },
    }


def _write_check_sh(path: pathlib.Path, *, executable: bool = True, content: str | None = None) -> None:
    body = content or (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'MODE="${1:---fast}"\n'
        'case "$MODE" in\n'
        "  --fast) echo fast ;;\n"
        "  --full) echo full ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    if executable:
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    else:
        path.chmod(0o644)


class TestScanRepo(unittest.TestCase):
    def test_scan_rust_and_ui_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "Cargo.toml").write_text('[package]\nname = "demo"\n', encoding="utf-8")
            (root / "AGENTS.md").write_text("# Rules\n", encoding="utf-8")
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "ci.yml").write_text(
                "jobs:\n  fmt:\n    steps:\n      - run: cargo fmt --all -- --check\n",
                encoding="utf-8",
            )
            scr_dir = root / ".github" / "scripts"
            scr_dir.mkdir(parents=True)
            (scr_dir / "check_architecture.py").write_text("print('ok')\n", encoding="utf-8")
            ui_dir = root / "crates" / "gate-inbound" / "assets"
            ui_dir.mkdir(parents=True)
            (ui_dir / "index.html").write_text("<html></html>\n", encoding="utf-8")

            profile = scan_repo.scan_repository(str(root), include_github=False)
            self.assertIn("rust", profile["stacks"])
            self.assertTrue(profile["has_ui"])
            self.assertIn("crates/gate-inbound/assets/**", profile["detected_ui_globs"])
            self.assertIn("AGENTS.md", profile["conventions"])
            self.assertIn(".github/scripts/check_architecture.py", profile["custom_scripts"])
            self.assertEqual(profile["ci_workflows"][0]["path"], ".github/workflows/ci.yml")
            self.assertIn(
                "cargo fmt --all -- --check",
                profile["ci_workflows"][0]["run_commands"],
            )
            self.assertIn("python3", profile["available_tools"])
            self.assertIsInstance(profile["visual_capture_tools"], list)
            self.assertIsInstance(profile["visual_capture_paths"], dict)
            self.assertEqual(sorted(profile["visual_capture_paths"].keys()), profile["visual_capture_tools"])
            self.assertNotIn("python", profile["stacks"])

    def test_scan_detects_bare_python_repo_without_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
            profile = scan_repo.scan_repository(str(root), include_github=False)
            self.assertEqual(profile["stacks"], ["python"])
            self.assertIsInstance(profile["visual_capture_paths"], dict)
            self.assertEqual(sorted(profile["visual_capture_paths"].keys()), profile["visual_capture_tools"])

    def test_scan_detects_local_visual_capture_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            local_bin = root / "node_modules" / ".bin"
            local_bin.mkdir(parents=True)
            pw = local_bin / "playwright"
            pw.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            pw.chmod(0o755)
            stryker = local_bin / "stryker"
            stryker.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            stryker.chmod(0o755)
            profile = scan_repo.scan_repository(str(root), include_github=False)
            self.assertIn("playwright", profile["visual_capture_tools"])
            self.assertIn("stryker", profile["available_tools"])

    def test_scan_typescript_web_repo_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "package.json").write_text(
                json.dumps({"scripts": {"lint": "eslint .", "test": "vitest run"}}),
                encoding="utf-8",
            )
            (root / "tsconfig.json").write_text("{}", encoding="utf-8")
            comp_dir = root / "src" / "components"
            comp_dir.mkdir(parents=True)
            (comp_dir / "Button.tsx").write_text("export const Button = () => null;\n", encoding="utf-8")

            res = subprocess.run(
                [sys.executable, str(SCAN_PATH), "--repo-dir", str(root), "--skip-github"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            profile = json.loads(res.stdout)
            self.assertIn("node", profile["stacks"])
            self.assertIn("typescript", profile["stacks"])
            self.assertTrue(profile["has_ui"])
            self.assertIn("src/components/**", profile["detected_ui_globs"])
            self.assertEqual(profile["package_scripts"]["lint"], "eslint .")


class TestValidateSetup(unittest.TestCase):
    def _create_valid_repo(self, root: pathlib.Path) -> None:
        cfg_path = root / ".factory" / "config.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(_valid_config(), indent=2), encoding="utf-8")
        _write_check_sh(root / ".factory" / "check.sh")
        (root / ".gitignore").write_text(".factory/runs/\n", encoding="utf-8")

    def test_valid_setup_passes_text_and_json_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self._create_valid_repo(root)

            res_txt = subprocess.run(
                [sys.executable, str(VAL_PATH), "--repo-dir", str(root)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_txt.returncode, 0, res_txt.stderr)
            self.assertEqual(res_txt.stdout.strip(), "OK")

            res_json = subprocess.run(
                [sys.executable, str(VAL_PATH), "--repo-dir", str(root), "--format", "json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_json.returncode, 0, res_json.stderr)
            self.assertEqual(json.loads(res_json.stdout), {"ok": True, "errors": []})

    def test_rejects_check_script_problems(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self._create_valid_repo(root)
            _write_check_sh(root / ".factory" / "check.sh", executable=False)
            errs = validate_setup.validate_setup(str(root))
            self.assertTrue(any("executable" in e for e in errs))

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self._create_valid_repo(root)
            _write_check_sh(
                root / ".factory" / "check.sh",
                executable=True,
                content="#!/usr/bin/env bash\n# --fast --full\nif then\n",
            )
            errs = validate_setup.validate_setup(str(root))
            self.assertTrue(any("bash -n" in e for e in errs))

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self._create_valid_repo(root)
            _write_check_sh(
                root / ".factory" / "check.sh",
                executable=True,
                content="#!/usr/bin/env bash\necho --fast\n",
            )
            errs = validate_setup.validate_setup(str(root))
            self.assertTrue(any("--full" in e for e in errs))

    def test_rejects_invalid_config_fields(self) -> None:
        bad_host = copy.deepcopy(_valid_config())
        bad_host["evidence"]["asset_host"] = "ftp"
        self.assertTrue(any("asset_host" in e for e in validate_setup.validate_config(bad_host)))

        bad_custom = copy.deepcopy(_valid_config())
        bad_custom["evidence"]["asset_host"] = "custom_command"
        self.assertTrue(
            any("custom_upload_command" in e for e in validate_setup.validate_config(bad_custom))
        )

        bad_retries = copy.deepcopy(_valid_config())
        bad_retries["builder"]["max_check_retries"] = 0
        self.assertTrue(
            any("max_check_retries" in e for e in validate_setup.validate_config(bad_retries))
        )

        good_missing = copy.deepcopy(_valid_config())
        good_missing["checks"]["missing_local_tools"] = [
            {
                "tool": "cargo-mutants",
                "ci_job": "mutants-diff",
                "install_hint": "cargo install cargo-mutants",
            }
        ]
        self.assertEqual(validate_setup.validate_config(good_missing), [])

        bad_missing_type = copy.deepcopy(_valid_config())
        bad_missing_type["checks"]["missing_local_tools"] = "cargo-mutants"
        self.assertTrue(
            any("missing_local_tools" in e for e in validate_setup.validate_config(bad_missing_type))
        )

        bad_missing_item = copy.deepcopy(_valid_config())
        bad_missing_item["checks"]["missing_local_tools"] = [{"tool": "cargo-mutants", "ci_job": ""}]
        errs_item = validate_setup.validate_config(bad_missing_item)
        self.assertTrue(any("ci_job" in e for e in errs_item))
        self.assertTrue(any("install_hint" in e for e in errs_item))

        good_threshold = copy.deepcopy(_valid_config())
        good_threshold["reviews"]["parallel_diff_line_threshold"] = 250
        self.assertEqual(validate_setup.validate_config(good_threshold), [])

        for bad_val in (0, "300", True):
            bad_threshold = copy.deepcopy(_valid_config())
            bad_threshold["reviews"]["parallel_diff_line_threshold"] = bad_val
            self.assertTrue(
                any("parallel_diff_line_threshold" in e for e in validate_setup.validate_config(bad_threshold)),
                f"Expected rejection for {bad_val!r}",
            )

    def test_rejects_bad_gitignore_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self._create_valid_repo(root)
            (root / ".gitignore").write_text(".factory/\n", encoding="utf-8")
            errs = validate_setup.validate_setup(str(root))
            self.assertTrue(any(".factory/runs/" in e for e in errs))
            self.assertTrue(any("ignores all of `.factory/`" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
