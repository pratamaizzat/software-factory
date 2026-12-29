from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "skills" / "builder" / "scripts" / "select_reviewers.py"


def _load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sel = _load_module("builder_select_reviewers", SCRIPT_PATH)


def _git(cwd: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)


def _config_with_ui() -> dict:
    return {
        "project": {"default_branch": "main"},
        "reviews": {
            "always": ["code", "security"],
            "conditional": [
                {"reviewer": "ui", "globs": ["crates/gate-inbound/assets/**", "**/*.css", "**/*.tsx"]},
                {"reviewer": "ux", "globs": ["crates/gate-inbound/assets/**", "**/*.html", "**/*.tsx"]},
            ],
        },
    }


class SelectReviewersTests(unittest.TestCase):
    def test_glob_match_patterns(self) -> None:
        self.assertTrue(sel.glob_match("crates/gate-inbound/assets/app.js", "crates/gate-inbound/assets/**"))
        self.assertTrue(sel.glob_match("crates/gate-inbound/assets/nested/style.css", "crates/gate-inbound/assets/**"))
        self.assertFalse(sel.glob_match("crates/gate-core/src/lib.rs", "crates/gate-inbound/assets/**"))

        self.assertTrue(sel.glob_match("App.tsx", "**/*.tsx"))
        self.assertTrue(sel.glob_match("web/src/App.tsx", "**/*.tsx"))
        self.assertFalse(sel.glob_match("web/src/App.ts", "**/*.tsx"))

        self.assertTrue(sel.glob_match("src/a.py", "src/?.py"))
        self.assertFalse(sel.glob_match("src/ab.py", "src/?.py"))

    def test_backend_only_diff_skips_ui_and_ux(self) -> None:
        result = sel.select_reviewers(
            _config_with_ui(),
            ["crates/gate-core/src/policy.rs", "tests/policy_test.rs"],
            base_ref="origin/main",
        )
        self.assertEqual([r["skill"] for r in result["selected_reviewers"]], ["review-code", "review-security"])
        self.assertEqual([r["skill"] for r in result["skipped_reviewers"]], ["review-ui", "review-ux"])

    def test_ui_and_backend_diff_activates_conditional_reviewers(self) -> None:
        result = sel.select_reviewers(
            _config_with_ui(),
            ["crates/gate-core/src/api.rs", "crates/gate-inbound/assets/index.html"],
            base_ref="origin/main",
        )
        self.assertEqual(
            [r["skill"] for r in result["selected_reviewers"]],
            ["review-code", "review-security", "review-ui", "review-ux"],
        )
        self.assertEqual(result["skipped_reviewers"], [])
        ui_entry = next(r for r in result["selected_reviewers"] if r["reviewer"] == "ui")
        self.assertEqual(ui_entry["matched_files"], ["crates/gate-inbound/assets/index.html"])

    def test_git_diff_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.name", "Test Bot")
            _git(repo, "config", "user.email", "test@example.com")
            (repo / ".factory").mkdir()
            (repo / ".factory" / "config.json").write_text(json.dumps(_config_with_ui()), encoding="utf-8")
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            _git(repo, "checkout", "-b", "factory/issue-7")
            (repo / "styles.css").write_text("body {}\n", encoding="utf-8")
            _git(repo, "add", "styles.css")
            _git(repo, "commit", "-m", "add styles")

            changed = sel.collect_changed_files(repo, "main")
            self.assertEqual(changed, ["styles.css"])
            result = sel.select_reviewers(_config_with_ui(), changed, base_ref="main")
            self.assertEqual(
                [r["reviewer"] for r in result["selected_reviewers"]],
                ["code", "security", "ui"],
            )
            self.assertEqual([r["reviewer"] for r in result["skipped_reviewers"]], ["ux"])


if __name__ == "__main__":
    unittest.main()
