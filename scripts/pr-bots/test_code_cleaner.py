"""Tests for the Code Cleaner role plugin."""

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROLE_PATH = HERE / "roles" / "code_cleaner.py"
SPEC = importlib.util.spec_from_file_location("code_cleaner_role", ROLE_PATH)
role = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(role)
common = role.common


class CandidateSelectionTest(unittest.TestCase):
    def test_prioritizes_recent_and_duplicated_files_and_filters_guardrails(self):
        paths = [
            "src/old.py",
            "src/recent.py",
            "src/duplicated.py",
            ".env",
            "db/migrations/001.sql",
            "package.json",
            "dist/bundle.js",
            "infra/k8s/base/ops/source/database/linear-migrations/app/001.sql",
            "openapi.yml",
        ]
        selected = role.select_candidates(
            paths,
            recent_paths=["src/recent.py"],
            duplication_scores={"src/duplicated.py": 9, "src/old.py": 1},
            limit=5,
        )
        self.assertEqual(
            selected[:3],
            ["src/recent.py", "src/duplicated.py", "src/old.py"],
        )
        for denied in (
            ".env",
            "db/migrations/001.sql",
            "package.json",
            "dist/bundle.js",
            "openapi.yml",
        ):
            self.assertNotIn(denied, selected)

    def test_candidate_limit(self):
        paths = ["src/a.py", "src/b.py", "src/c.py"]
        self.assertEqual(role.select_candidates(paths, limit=2), ["src/a.py", "src/b.py"])

    def test_prefilter_caps_candidates_and_skips_empty_slices(self):
        paths = ["src/e.py", "src/a.py", "src/c.py", "src/b.py", "src/d.py"]
        result = role.prefilter("/tmp", paths)
        self.assertEqual(len(result["paths"]), 3)
        self.assertEqual(len(result["evidence"]), 3)
        self.assertTrue(set(result["paths"]).issubset(set(paths)))
        self.assertEqual(role.prefilter("/tmp", [])["paths"], [])


class GuardrailTest(unittest.TestCase):
    def test_accepts_small_safe_cleanup(self):
        self.assertTrue(
            role.validate_patch(
                {"patch": "+import helper from './helper.js'\n"},
                ["src/a.ts", "src/b.ts"],
            )
        )

    def test_rejects_migration_env_manifest_and_oversized_diffs(self):
        for path in (
            "db/migrations/001.sql",
            ".env.example",
            "package.json",
            "dist/app.js",
            "openapi.yml",
        ):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch({"patch": "+// cleanup\n"}, [path])
        too_many = ["src/file" + str(index) + ".ts" for index in range(9)]
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+// cleanup\n"}, too_many)
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+// cleanup\n"}, [])

    def test_rejects_behavior_sensitive_diff_markers(self):
        patches = [
            "+CREATE TABLE users (id int);\n",
            "+const value = process.env.SECRET_NAME;\n",
            "+await fetch('https://example.invalid/data');\n",
        ]
        for patch in patches:
            with self.assertRaises(common.BotRefusal):
                role.validate_patch({"patch": patch}, ["src/a.ts"])

    def test_route_action(self):
        self.assertEqual(role.route_action("high", checks_passed=True), "pr")
        self.assertEqual(role.route_action("high", checks_passed=False), "issue")
        self.assertEqual(
            role.route_action("high", checks_passed=True, operator_choice=True),
            "issue",
        )
        self.assertEqual(
            role.route_action("high", behavior_preserving=False), "issue"
        )
        self.assertEqual(role.route_action("low", checks_passed=True), "skip")
        self.assertEqual(role.route_action("high", sensitive=True), "private")
        self.assertIn("deduped issue", role.PROMPT)
        self.assertIn("ready-for-review PR", role.PROMPT)


if __name__ == "__main__":
    unittest.main()
