"""Tests for the Test Gaps role plugin."""

import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROLE_PATH = HERE / "roles" / "test_gaps.py"
SPEC = importlib.util.spec_from_file_location("test_gaps_role", ROLE_PATH)
role = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(role)
common = role.common


class CandidateSelectionTest(unittest.TestCase):
    def test_prioritizes_recent_and_low_coverage_source_modules(self):
        paths = [
            "src/old.py",
            "src/recent.py",
            "src/uncovered.py",
            "src/auth.test.ts",
            "tests/test_auth.py",
            "docs/guide.md",
            ".env",
            "package.json",
            "db/migrations/001.sql",
        ]
        selected = role.select_candidates(
            paths,
            recent_paths=["src/recent.py"],
            coverage_scores={
                "src/old.py": 0.9,
                "src/uncovered.py": 0.0,
                "src/recent.py": 0.5,
            },
            limit=5,
        )
        self.assertEqual(
            selected,
            ["src/recent.py", "src/uncovered.py", "src/old.py"],
        )

    def test_candidate_limit_and_non_source_filtering(self):
        paths = [
            "packages/api/src/a.ts",
            "packages/api/src/b.tsx",
            "packages/api/src/c.test.ts",
            "README.md",
            "package.json",
        ]
        self.assertEqual(
            role.select_candidates(paths, limit=1),
            ["packages/api/src/a.ts"],
        )


class GuardrailTest(unittest.TestCase):
    def test_allows_test_paths(self):
        for path in (
            "tests/test_auth.py",
            "src/auth/permissions.test.ts",
            "packages/ui/__tests__/parser.spec.tsx",
            "tests/helpers/session_fixture.ts",
            "apps/api/src/expiry_test.py",
        ):
            self.assertTrue(role.is_allowed_path(path), path)

    def test_rejects_non_test_paths(self):
        for path in (
            "src/auth/permissions.ts",
            "apps/api/src/routes/items.ts",
            "README.md",
            "docs/test-gaps.md",
            "package.json",
            ".env",
            "db/migrations/001.sql",
            ".llm/plans/active/bot-test-gaps/00-master-plan.md",
        ):
            self.assertFalse(role.is_allowed_path(path), path)

    def test_validate_patch_accepts_test_only_diff(self):
        self.assertTrue(
            role.validate_patch(
                {"patch": "+def test_auth_denies_expired_session(): ...\n"},
                [
                    "tests/test_auth.py",
                    "src/auth/permissions.test.ts",
                ],
            )
        )

    def test_validate_patch_rejects_non_test_file_paths(self):
        for path in (
            "src/auth/permissions.ts",
            "apps/api/src/routes/items.ts",
            "README.md",
            "package.json",
        ):
            with self.assertRaises(common.BotRefusal) as caught:
                role.validate_patch({"patch": "+test\n"}, [path])
            self.assertIn("non-test path", str(caught.exception))
        for path in (
            ".env",
            "db/migrations/001.sql",
            ".llm/plans/active/bot-test-gaps/00-master-plan.md",
        ):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch({"patch": "+test\n"}, [path])

    def test_validate_patch_rejects_mixed_production_and_test_diff(self):
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(
                {"patch": "+test\n"},
                ["tests/test_auth.py", "src/auth/permissions.ts"],
            )
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+test\n"}, [])

    def test_validate_patch_rejects_oversized_test_diff(self):
        too_many = ["tests/test_file" + str(index) + ".py" for index in range(9)]
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+test\n"}, too_many)


class FlakeCheckTest(unittest.TestCase):
    def test_runs_command_twice_within_timeout_budget(self):
        calls = []

        def runner(args, **kwargs):
            calls.append((args, kwargs))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(role.subprocess, "run", side_effect=AssertionError):
            result = role.run_flake_check("/tmp/repo", "pytest tests/test_auth.py", runner=runner)
        self.assertEqual(result, 2)
        self.assertEqual(len(calls), 2)
        for args, kwargs in calls:
            self.assertEqual(args, ["bash", "-lc", "pytest tests/test_auth.py"])
            self.assertEqual(kwargs["cwd"], "/tmp/repo")
            self.assertEqual(kwargs["timeout"], role.TEST_TIMEOUT_SECONDS)
            self.assertFalse(kwargs["check"])

    def test_fails_closed_when_second_run_fails(self):
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            code = 0 if len(calls) == 1 else 1
            return mock.Mock(returncode=code, stdout="", stderr="")

        with self.assertRaises(common.VerificationFailure) as caught:
            role.run_flake_check("/tmp/repo", "pytest tests/test_auth.py", runner=runner)
        self.assertEqual(len(calls), 2)
        self.assertEqual(caught.exception.check_index, 1)
        self.assertEqual(caught.exception.exit_code, 1)

    def test_fails_closed_on_timeout(self):
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            if len(calls) == 2:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return mock.Mock(returncode=0, stdout="", stderr="")

        with self.assertRaises(common.VerificationFailure) as caught:
            role.run_flake_check("/tmp/repo", "pytest tests/test_auth.py", runner=runner)
        self.assertEqual(len(calls), 2)
        self.assertEqual(caught.exception.check_index, 1)

    def test_rejects_empty_command_or_over_budget_timeout(self):
        with self.assertRaises(common.BotRefusal):
            role.run_flake_check("/tmp/repo", "  ", runner=lambda *a, **k: None)
        with self.assertRaises(common.BotRefusal):
            role.run_flake_check(
                "/tmp/repo",
                "pytest tests/test_auth.py",
                timeout=role.TEST_TIMEOUT_SECONDS + 1,
                runner=lambda *a, **k: None,
            )


class RoutingTest(unittest.TestCase):
    def test_pr_only_when_checks_and_flake_check_pass(self):
        self.assertEqual(
            role.route_action(
                "high", checks_passed=True, flake_check_passed=True
            ),
            "pr",
        )
        self.assertEqual(
            role.route_action(
                "high", checks_passed=True, flake_check_passed=False
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action(
                "high", checks_passed=False, flake_check_passed=True
            ),
            "issue",
        )

    def test_bug_discovery_escalates_to_issue_even_with_passing_checks(self):
        self.assertEqual(
            role.route_action(
                "high",
                checks_passed=True,
                flake_check_passed=True,
                production_bug=True,
            ),
            "issue",
        )

    def test_sensitive_bug_uses_private_path(self):
        self.assertEqual(
            role.route_action(
                "high",
                checks_passed=True,
                flake_check_passed=True,
                production_bug=True,
                sensitive=True,
            ),
            "private",
        )

    def test_ambiguity_and_low_confidence(self):
        self.assertEqual(
            role.route_action(
                "high",
                checks_passed=True,
                flake_check_passed=True,
                operator_choice=True,
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action("low", checks_passed=True, flake_check_passed=True),
            "skip",
        )
        self.assertIn("Test files ONLY", role.PROMPT)
        self.assertIn("10 second", role.PROMPT)
        self.assertIn("never modify production source files", role.PROMPT.lower())
        self.assertIn("deduped GitHub issue", role.PROMPT)


class PrefilterTest(unittest.TestCase):
    def test_prefilter_bounds_no_history_pass_to_three_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(6):
                (root / ("module" + str(index) + ".py")).write_text(
                    "def value():\n    return 1\n", encoding="utf-8"
                )
            (root / "test_module.py").write_text(
                "def test_value():\n    pass\n", encoding="utf-8"
            )
            files = [
                "module" + str(index) + ".py" for index in range(6)
            ] + ["test_module.py", "README.md"]
            result = role.prefilter(root, files)
        self.assertEqual(len(result["paths"]), 3)
        self.assertTrue(all(path.endswith(".py") for path in result["paths"]))
        self.assertTrue(
            all(not path.startswith("test_") for path in result["paths"])
        )
        self.assertEqual(result["evidence"][0]["history"], False)
        self.assertEqual(role.prefilter(root, [])["paths"], [])

    def test_prefilter_uses_recent_history_when_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = [
                "module" + str(index) + ".py" for index in range(6)
            ]
            for path in files:
                (root / path).write_text("value = 1\n", encoding="utf-8")
            result = role.prefilter(
                root,
                files,
                recent_paths=["module5.py", "module4.py"],
                coverage_scores={"module5.py": 0.1},
            )
        self.assertEqual(result["paths"][0], "module5.py")
        self.assertLessEqual(len(result["paths"]), 5)
        self.assertTrue(all(item["history"] for item in result["evidence"]))


if __name__ == "__main__":
    unittest.main()
