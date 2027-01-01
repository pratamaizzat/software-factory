from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"

VENDOR_TERMS_RE = re.compile(
    r"\b("
    r"antigravity|claude|codex|flash|haiku|luna|"
    r"read_file|run_command|edit_file|"
    r"disallowedTools|sandbox_mode|ask_question|AskUserQuestion"
    r")\b",
    re.IGNORECASE,
)
LOCAL_PATH_RE = re.compile(r"(/Users/|/home/)")
FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---(?:\n|\Z)", re.DOTALL)
TOP_LEVEL_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")


def parse_frontmatter(text: str) -> tuple[dict[str, str] | None, str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None, text
    raw = match.group(1)
    fields: dict[str, str] = {}
    current_key: str | None = None
    for line in raw.splitlines():
        if not line.strip():
            continue
        if line[0].isspace():
            if current_key is not None:
                fields[current_key] = (fields[current_key] + " " + line.strip()).strip()
            continue
        key_match = TOP_LEVEL_KEY_RE.match(line)
        if not key_match:
            continue
        current_key = key_match.group(1)
        value = key_match.group(2).strip()
        if value in {">", ">-", "|", "|-"}:
            value = ""
        fields[current_key] = value
    return fields, text[match.end():]


class SkillAndRepoHygieneTests(unittest.TestCase):
    def test_plugin_manifest_and_logo_exist(self) -> None:
        manifest_path = REPO_ROOT / "plugin.json"
        self.assertTrue(manifest_path.is_file(), "plugin.json must exist")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        for key in ("name", "displayName", "version", "description", "logo"):
            self.assertIn(key, manifest, f"plugin.json missing required key: {key}")
            self.assertTrue(
                isinstance(manifest[key], str) and manifest[key].strip(),
                f"plugin.json key {key!r} must be a non-empty string",
            )

        self.assertNotIn("Starter plugin", manifest["description"])
        logo_path = REPO_ROOT / manifest["logo"]
        self.assertTrue(logo_path.is_file(), f"logo file not found: {logo_path}")

    def test_plugin_manifests_stay_in_sync(self) -> None:
        manifest = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        packaging = REPO_ROOT / ".claude-plugin"
        other = json.loads((packaging / "plugin.json").read_text(encoding="utf-8"))
        for key in manifest.keys() - {"logo"}:
            self.assertEqual(other.get(key), manifest[key], f"manifest mismatch: {key}")

        marketplace = json.loads((packaging / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in marketplace["plugins"]], [manifest["name"]])

    def test_no_unused_starter_boilerplate_remains(self) -> None:
        for rel in ("hooks.json", "rules", "scripts", "skills/scaffold-feature"):
            self.assertFalse(
                (REPO_ROOT / rel).exists(),
                f"unused starter boilerplate should not exist: {rel}",
            )

    def test_skill_frontmatter_is_minimal_and_matches_directory(self) -> None:
        skill_dirs = sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir())
        self.assertGreater(len(skill_dirs), 0, "expected at least one skill directory")

        for skill_dir in skill_dirs:
            skill_md = skill_dir / "SKILL.md"
            self.assertTrue(skill_md.is_file(), f"missing SKILL.md in {skill_dir}")
            fields, _ = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
            self.assertIsNotNone(fields, f"{skill_md} must begin with YAML frontmatter")
            assert fields is not None
            self.assertEqual(
                set(fields.keys()),
                {"name", "description"},
                f"{skill_md} frontmatter must contain only name and description",
            )
            self.assertEqual(
                fields["name"],
                skill_dir.name,
                f"{skill_md} name must match directory name {skill_dir.name!r}",
            )
            self.assertTrue(
                fields["description"].strip(),
                f"{skill_md} description must be non-empty",
            )

    def test_skills_are_vendor_neutral_and_free_of_local_paths(self) -> None:
        doc_files = sorted(
            list(SKILLS_DIR.glob("*/SKILL.md")) + list(SKILLS_DIR.glob("*/AGENT-BRIEF.md"))
        )
        self.assertGreater(len(doc_files), 0, "expected skill markdown files to check")

        violations: list[str] = []
        for path in doc_files:
            rel = path.relative_to(REPO_ROOT)
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                for match in VENDOR_TERMS_RE.finditer(line):
                    violations.append(f"{rel}:{lineno}: vendor term {match.group(0)!r}")
                for match in LOCAL_PATH_RE.finditer(line):
                    violations.append(f"{rel}:{lineno}: local path {match.group(0)!r}")

        self.assertEqual(violations, [], "Hygiene violations:\n" + "\n".join(violations))

    def test_readme_has_no_local_paths_and_lists_all_skills(self) -> None:
        readme_path = REPO_ROOT / "README.md"
        self.assertTrue(readme_path.is_file(), "README.md must exist")
        content = readme_path.read_text(encoding="utf-8")

        self.assertIsNone(
            LOCAL_PATH_RE.search(content),
            "README.md must not contain hardcoded local home paths",
        )

        for skill_dir in sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir()):
            self.assertIn(
                skill_dir.name,
                content,
                f"README.md should document skill {skill_dir.name!r}",
            )

    def test_all_skill_scripts_compile(self) -> None:
        scripts = sorted(SKILLS_DIR.glob("*/scripts/*.py"))
        self.assertGreater(len(scripts), 0, "expected Python helper scripts under skills/")

        for script_path in scripts:
            source = script_path.read_text(encoding="utf-8")
            compile(source, str(script_path), "exec")


if __name__ == "__main__":
    unittest.main()
