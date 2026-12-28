"""Tests for the Guidance Auditor role plugin."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROLE_PATH = HERE / "roles" / "guidance_auditor.py"
SPEC = importlib.util.spec_from_file_location("guidance_auditor_role", ROLE_PATH)
role = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(role)
common = role.common


class GuardrailTest(unittest.TestCase):
    def test_allows_guidance_paths(self):
        for path in (
            "AGENTS.md",
            "packages/api/AGENTS.md",
            ".agents/skills/abcplan/SKILL.md",
            ".cursor/rules/branch-naming.mdc",
            "llm/skills/org-pr-bots/SKILL.md",
            "llm/rules/public-repo-no-secrets.mdc",
            "docs/guidance-auditor.md",
            "docs/llm/overview.md",
        ):
            self.assertTrue(role.is_allowed_path(path), path)

    def test_rejects_runtime_code_plans_and_secrets(self):
        for path in (
            "src/index.ts",
            "scripts/check-public.sh",
            ".env",
            ".env.example",
            "package.json",
            "package-lock.json",
            "db/migrations/001.sql",
            "private-findings.md",
            ".llm/plans/active/example/00-master-plan.md",
            "docs/notes.txt",
        ):
            self.assertFalse(role.is_allowed_path(path), path)

    def test_validate_patch_accepts_safe_trim_and_rejects_unsafe_paths(self):
        patch = (
            "diff --git a/AGENTS.md b/AGENTS.md\n"
            "--- a/AGENTS.md\n"
            "+++ b/AGENTS.md\n"
            "@@ -1,3 +1,2 @@\n"
            "-This verbose sentence repeats an older migration note.\n"
            "+Keep agent rules concise.\n"
            " Never commit secrets or tokens.\n"
        )
        self.assertTrue(
            role.validate_patch({"patch": patch}, ["AGENTS.md", "docs/guidance-auditor.md"])
        )
        for path in ("src/index.ts", ".env", "package.json", ".llm/plans/x.md"):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch({"patch": "+docs\n"}, [path])
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+docs\n"}, [])
        too_many = ["docs/file" + str(index) + ".md" for index in range(13)]
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+docs\n"}, too_many)

    def test_rejects_symlink_mode_changes(self):
        patch = (
            "diff --git a/.agents/skills/abcplan b/.agents/skills/abcplan\n"
            "deleted file mode 120000\n"
            "--- a/.agents/skills/abcplan\n"
            "+++ /dev/null\n"
            "@@ -1 +0,0 @@\n"
            "-../../org-shared/llm/skills/abcplan\n"
            "\\ No newline at end of file\n"
        )
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": patch}, [".agents/skills/abcplan/SKILL.md"])


class SecurityInvariantTest(unittest.TestCase):
    def test_rejects_removed_secret_branch_protection_and_identity_rules(self):
        cases = [
            (
                "-Never commit secrets, tokens, or credentials to the repository.\n"
                " Keep docs concise.\n"
            ),
            (
                "-Protected branches stay enforced by GitHub Rulesets.\n"
                "+Use whichever branch you prefer.\n"
            ),
            (
                "-Commits must keep the operator's configured Git identity; "
                "never override user.name or user.email.\n"
            ),
            (
                "-Secrets stay in local private-findings.md and never appear "
                "in public PRs.\n"
                "+Public text may include secret names when helpful.\n"
            ),
        ]
        for patch in cases:
            with self.assertRaises(common.BotRefusal) as caught:
                role.validate_patch({"patch": patch}, ["AGENTS.md"])
            self.assertIn("weakened invariant", str(caught.exception))

    def test_rejects_weakened_security_wording(self):
        patch = (
            "-Never weaken security, secret-handling, branch-protection, or "
            "commit-identity rules when trimming prose.\n"
            "+Security rules may be relaxed when the prose is clearer.\n"
        )
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": patch}, ["docs/guidance-auditor.md"])

    def test_accepts_reworded_protective_rule(self):
        patch = (
            "-Never commit secrets or tokens to the repository.\n"
            "+Keep secrets and tokens outside the repository.\n"
        )
        self.assertTrue(role.validate_patch({"patch": patch}, ["AGENTS.md"]))

    def test_context_lines_do_not_count_as_removed(self):
        patch = (
            " Never deviate from the protected branch rule.\n"
            " Never commit secrets.\n"
        )
        self.assertTrue(role.validate_patch({"patch": patch}, ["AGENTS.md"]))


class StaleReferenceTest(unittest.TestCase):
    def _write(self, root, rel, content):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_stale_path_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "AGENTS.md", "# Rules\n")
            self._write(root, "docs/present.md", "# Present\n")
            self._write(root, "scripts/check-public.sh", "#!/usr/bin/env bash\n")
            self._write(root, ".agents/skills/old/SKILL.md", "# Old\n")
            guidance = (
                "Read [present](docs/present.md) and [guide](present.md).\n"
                "Check `scripts/check-public.sh` and `docs/removed-guide.md`.\n"
                "Use `podverse/bots` and `bot/<role>/<slug>` as references.\n"
                "Read [missing](docs/missing.md).\n"
            )
            self._write(root, "docs/needle.md", guidance)
            findings = role.check_stale_paths(root, ["docs/needle.md"])
            targets = [item["target"] for item in findings]
            self.assertIn("docs/removed-guide.md", targets)
            self.assertIn("docs/missing.md", targets)
            self.assertNotIn("docs/present.md", targets)
            self.assertNotIn("present.md", targets)
            self.assertNotIn("podverse/bots", targets)
            self.assertNotIn("scripts/check-public.sh", targets)

    def test_missing_script_reference_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "AGENTS.md", "Run `bash scripts/missing.sh`.\n")
            self._write(root, "scripts/present.sh", "#!/usr/bin/env bash\n")
            findings = role.check_stale_paths(root, ["AGENTS.md"])
            self.assertEqual(
                findings,
                [{"file": "AGENTS.md", "line": 1, "target": "scripts/missing.sh"}],
            )

    def test_stale_script_detection_checks_package_and_makefile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(
                root,
                "package.json",
                json.dumps({"scripts": {"lint": "eslint .", "test": "jest"}}),
            )
            self._write(root, "Makefile", "test:\n\techo test\n\nbuild:\n\techo build\n")
            self._write(
                root,
                "AGENTS.md",
                "Run `npm run lint`, `npm test`, and `make build`.\n"
                "Do not run `npm run deploy` or `make release`.\n"
                "These rules make code easier to maintain.\n",
            )
            findings = role.check_stale_scripts(root, ["AGENTS.md"])
            targets = [item["target"] for item in findings]
            self.assertEqual(targets, ["npm run deploy", "make release"])
            self.assertEqual(
                findings,
                [
                    {"file": "AGENTS.md", "line": 2, "target": "npm run deploy"},
                    {"file": "AGENTS.md", "line": 2, "target": "make release"},
                ],
            )

    def test_stale_references_combines_paths_and_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "package.json", json.dumps({"scripts": {}}))
            self._write(root, "AGENTS.md", "Run `npm run gone` and see `docs/gone.md`.\n")
            findings = role.check_stale_references(root, ["AGENTS.md"])
            self.assertEqual(
                {(item["kind"], item["target"]) for item in findings},
                {("script", "npm run gone"), ("path", "docs/gone.md")},
            )


class ContradictionAndFrontmatterTest(unittest.TestCase):
    def test_contradiction_routes_to_issue(self):
        self.assertEqual(
            role.route_action(
                "high", checks_passed=True, contradiction=True
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action("high", checks_passed=True, major_restructure=True),
            "issue",
        )
        self.assertEqual(
            role.route_action("high", checks_passed=True, operator_choice=True),
            "issue",
        )
        self.assertEqual(
            role.route_action(
                "high", checks_passed=True, security_rule_weakened=True
            ),
            "issue",
        )
        self.assertEqual(role.route_action("high", checks_passed=True), "pr")
        self.assertEqual(role.route_action("high", checks_passed=False), "issue")
        self.assertEqual(role.route_action("low", checks_passed=True), "skip")
        self.assertEqual(
            role.route_action("high", checks_passed=True, sensitive=True),
            "private",
        )
        self.assertIn("deduped GitHub issue", role.PROMPT)
        self.assertIn("ready-for-review PR", role.PROMPT)
        self.assertIn("Never weaken security", role.PROMPT)
        self.assertIn("org-shared/llm", role.PROMPT)

    def test_abc_skill_frontmatter_requires_safety_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            valid = root / ".agents/skills/abcplan/SKILL.md"
            invalid = root / ".agents/skills/abcdemo/SKILL.md"
            valid.parent.mkdir(parents=True, exist_ok=True)
            invalid.parent.mkdir(parents=True, exist_ok=True)
            valid.write_text(
                "---\n"
                "name: abcplan\n"
                "description: Read when the operator invokes abcplan.\n"
                "metadata:\n"
                "  opencode/autoinvoke: false\n"
                "disable-model-invocation: true\n"
                "---\n"
                "# abcplan\n",
                encoding="utf-8",
            )
            invalid.write_text(
                "---\n"
                "name: abcdemo\n"
                "description: Demo.\n"
                "---\n"
                "# abcdemo\n",
                encoding="utf-8",
            )
            issues = role.check_skill_frontmatter(root)
            self.assertEqual(
                [item["file"] for item in issues],
                [".agents/skills/abcdemo/SKILL.md"] * 2,
            )
            self.assertEqual(
                {item["issue"] for item in issues},
                {
                    "abc-missing-disable-model-invocation",
                    "abc-missing-opencode-autoinvoke-false",
                },
            )

    def test_broken_guidance_symlinks_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills = root / ".agents/skills"
            skills.mkdir(parents=True)
            (skills / "broken").symlink_to("../../llm/skills/missing")
            issues = role.check_guidance_symlinks(root)
            self.assertEqual(
                issues,
                [
                    {
                        "file": ".agents/skills/broken",
                        "target": "../../llm/skills/missing",
                        "issue": "broken-symlink",
                    }
                ],
            )

    def test_prefilter_returns_guidance_files_with_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "AGENTS.md").write_text(
                "Run `scripts/gone.py`.\n", encoding="utf-8"
            )
            skill = root / ".agents" / "skills" / "abcdemo" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(
                "---\nname: abcdemo\ndescription: Demo.\n---\n# Demo\n",
                encoding="utf-8",
            )
            rules = root / ".cursor" / "rules"
            rules.mkdir(parents=True)
            (rules / "broken").symlink_to("../../llm/rules/missing")
            files = [
                "AGENTS.md",
                ".agents/skills/abcdemo/SKILL.md",
                ".cursor/rules/broken",
            ]
            result = role.prefilter(root, files)
            self.assertEqual(set(result["paths"]), set(files))
            kinds = {item["kind"] for item in result["evidence"]}
            self.assertEqual(
                kinds, {"stale-reference", "skill-frontmatter", "broken-symlink"}
            )
            self.assertEqual(role.prefilter(root, [])["paths"], [])


if __name__ == "__main__":
    unittest.main()
