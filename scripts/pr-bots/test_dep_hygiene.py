"""Tests for the Dep Hygiene role plugin."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROLE_PATH = HERE / "roles" / "dep_hygiene.py"
SPEC = importlib.util.spec_from_file_location("dep_hygiene_role", ROLE_PATH)
role = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(role)
common = role.common

OLD_SHA = "a" * 40
NEW_SHA = "b" * 40
LINK_SCRIPT = "./org-shared/llm/link-into-consumer.sh"
CHECK_SCRIPT = "./org-shared/llm/scripts/check-submodule.sh"


def write_repo(tmp, files):
    root = Path(tmp)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def make_git_runner(recorded=OLD_SHA, upstream=NEW_SHA, ancestors=None, fail=()):
    calls = []
    ancestors = ancestors or {}
    fail = set(fail)

    def runner(argv, cwd):
        calls.append((list(argv), str(cwd)))
        key = " ".join(argv)
        if key in fail:
            return 1, "", "failed"
        if argv[:3] == ["git", "rev-parse", "HEAD:org-shared"]:
            return 0, recorded + "\n", ""
        if argv[:2] == ["git", "ls-remote"]:
            return 0, upstream + "\trefs/heads/main\n", ""
        if "merge-base" in argv:
            index = argv.index("merge-base")
            older = argv[index + 2]
            newer = argv[index + 3]
            return ancestors.get((older, newer), 1), "", ""
        return 0, "", ""

    runner.calls = calls
    return runner


class GuardrailAndRoutingTest(unittest.TestCase):
    def test_allows_manifest_lockfile_and_sync_paths(self):
        for path in (
            "package.json",
            "apps/web/package.json",
            "package-lock.json",
            "apps/web/pnpm-lock.yaml",
            "org-shared",
            ".cursor/rules/example.mdc",
            ".cursor/prompts/example.md",
            ".cursor/skills/example",
            ".agents/skills/example",
        ):
            self.assertTrue(role.is_allowed_path(path), path)

    def test_rejects_runtime_code_secrets_migrations_and_docs(self):
        for path in (
            "apps/api/src/index.ts",
            "docs/guide.md",
            "db/migrations/001.sql",
            ".env",
            ".env.example",
            "secrets/app.json",
            ".llm/plans/active/x.md",
            "dist/bundle.js",
        ):
            self.assertFalse(role.is_allowed_path(path), path)

    def test_mobile_lockfile_requires_explicit_verification(self):
        path = "apps/mobile/package-lock.json"
        self.assertTrue(role.is_mobile_lockfile(path))
        self.assertFalse(role.is_allowed_path(path))
        self.assertTrue(role.is_allowed_path(path, mobile_verification=True))
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+lock\n"}, [path])
        self.assertTrue(
            role.validate_patch(
                {"patch": "+lock\n"}, [path], mobile_verification=True
            )
        )

    def test_validate_patch_rejects_mixed_and_unrelated_paths(self):
        self.assertTrue(
            role.validate_patch(
                {"patch": "+deps\n"},
                ["package.json", "package-lock.json", "packages/a/package.json"],
            )
        )
        self.assertTrue(
            role.validate_patch(
                {"patch": "+sync\n"},
                ["org-shared", ".cursor/rules/a.mdc", ".agents/skills/a"],
            )
        )
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(
                {"patch": "+mixed\n"},
                ["org-shared", "package.json"],
            )
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+code\n"}, ["apps/api/src/index.ts"])
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+code\n"}, [])
        with self.assertRaises(common.BotRefusal):
            role.validate_org_shared_sync_paths(["org-shared", "package.json"])
        self.assertTrue(
            role.validate_org_shared_sync_paths(
                ["org-shared", ".cursor/rules/a.mdc"]
            )
        )

    def test_tier_violations_route_to_issue(self):
        for kind in (
            "architecture-tier-dependencies",
            "tier-violation",
            "major-dependency-replacement",
            "npm-audit",
            "lockfile-overhaul",
        ):
            self.assertEqual(
                role.route_action(
                    kind, confidence="low", checks_passed=True
                ),
                "issue",
            )
            self.assertEqual(
                role.route_action(kind, confidence="high", checks_passed=True),
                "issue",
            )

    def test_route_action_pr_issue_skip_private(self):
        self.assertEqual(
            role.route_action(
                "unused-dependency", confidence="high", checks_passed=True
            ),
            "pr",
        )
        self.assertEqual(
            role.route_action(
                "org-shared-sync", confidence="high", checks_passed=True
            ),
            "pr",
        )
        self.assertEqual(
            role.route_action(
                "unused-dependency", confidence="high", checks_passed=False
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action(
                "unused-dependency", confidence="medium", checks_passed=True
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action(
                "unused-dependency", confidence="low", checks_passed=True
            ),
            "skip",
        )
        self.assertEqual(
            role.route_action(
                "org-shared-sync", confidence="high", checks_passed=True, sensitive=True
            ),
            "private",
        )
        self.assertEqual(
            role.route_action("version-bump", confidence="high", checks_passed=True),
            "skip",
        )
        self.assertEqual(
            role.route_action(
                "unused-dependency",
                confidence="high",
                checks_passed=True,
                mobile_lockfile=True,
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action(
                "unused-dependency",
                confidence="high",
                checks_passed=True,
                mobile_lockfile=True,
                mobile_verification=True,
            ),
            "pr",
        )

    def test_prompt_guardrails(self):
        self.assertIn("Never duplicate Renovate", role.PROMPT)
        self.assertIn("ready-for-review PR", role.PROMPT)
        self.assertIn("never draft", role.PROMPT)
        self.assertIn("mobile standalone Expo lockfiles", role.PROMPT)
        self.assertIn("deduped GitHub issue", role.PROMPT)
        self.assertIn("architecture-tier-dependencies", role.PROMPT)


class OrgSharedSyncTest(unittest.TestCase):
    GITMODULES = (
        '[submodule "org-shared"]\n'
        "    path = org-shared\n"
        "    url = https://github.com/podverse/org-shared.git\n"
    )

    def test_gitmodules_detection(self):
        sections = role.parse_gitmodules(self.GITMODULES)
        self.assertIn("org-shared", sections)
        info = role.find_org_shared_submodule(self.GITMODULES)
        self.assertEqual(info["path"], "org-shared")
        self.assertIsNone(role.find_org_shared_submodule(""))

    def test_detect_lag_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_repo(tmp, {".gitmodules": self.GITMODULES})
            behind = role.detect_org_shared_lag(
                root,
                runner=make_git_runner(
                    ancestors={(OLD_SHA, NEW_SHA): 0}
                ),
            )
            self.assertEqual(behind["status"], "behind")
            self.assertTrue(behind["behind"])
            self.assertEqual(behind["recorded"], OLD_SHA)
            self.assertEqual(behind["upstream"], NEW_SHA)

            current = role.detect_org_shared_lag(
                root, runner=make_git_runner(recorded=NEW_SHA)
            )
            self.assertEqual(current["status"], "current")
            self.assertFalse(current["behind"])

            ahead = role.detect_org_shared_lag(
                root,
                runner=make_git_runner(
                    ancestors={(OLD_SHA, NEW_SHA): 1, (NEW_SHA, OLD_SHA): 0}
                ),
            )
            self.assertEqual(ahead["status"], "ahead")
            self.assertFalse(ahead["behind"])

            diverged = role.detect_org_shared_lag(
                root,
                runner=make_git_runner(ancestors={}),
            )
            self.assertEqual(diverged["status"], "diverged")
            self.assertFalse(diverged["behind"])

        with tempfile.TemporaryDirectory() as tmp:
            missing = role.detect_org_shared_lag(tmp, upstream_commit=NEW_SHA)
            self.assertEqual(missing["status"], "not-configured")

    def test_sync_flow_updates_pointer_links_and_verifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_repo(tmp, {".gitmodules": self.GITMODULES})
            runner = make_git_runner(
                ancestors={(OLD_SHA, NEW_SHA): 0}
            )
            result = role.sync_org_shared(
                root, upstream_commit=NEW_SHA, runner=runner
            )
            self.assertEqual(result["status"], "synced")
            self.assertTrue(result["updated"])
            self.assertEqual(result["recorded"], OLD_SHA)
            self.assertEqual(result["upstream"], NEW_SHA)
            step_names = [step["step"] for step in result["steps"]]
            self.assertEqual(
                step_names,
                [
                    "record-pointer",
                    "fetch-upstream",
                    "check-fast-forward",
                    "checkout-upstream",
                    "stage-pointer",
                    "link-guidance",
                    "stage-guidance-links",
                    "verify-submodule",
                ],
            )
            commands = [" ".join(step["argv"]) for step in result["steps"]]
            self.assertIn(
                "git -C org-shared fetch https://github.com/podverse/org-shared.git main",
                commands,
            )
            self.assertIn(
                "git -C org-shared checkout --detach " + NEW_SHA, commands
            )
            self.assertIn("git add org-shared", commands)
            self.assertIn(LINK_SCRIPT, commands)
            self.assertIn(CHECK_SCRIPT, commands)

    def test_sync_flow_refuses_diverged_and_stops_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_repo(tmp, {".gitmodules": self.GITMODULES})
            diverged = role.sync_org_shared(
                root,
                upstream_commit=NEW_SHA,
                runner=make_git_runner(ancestors={}),
            )
            self.assertEqual(diverged["status"], "diverged")
            self.assertFalse(diverged["updated"])
            step_names = [step["step"] for step in diverged["steps"]]
            self.assertNotIn("checkout-upstream", step_names)
            self.assertNotIn("link-guidance", step_names)

            current = role.sync_org_shared(
                root,
                upstream_commit=NEW_SHA,
                runner=make_git_runner(recorded=NEW_SHA),
            )
            self.assertEqual(current["status"], "current")
            self.assertFalse(current["updated"])

            failing_runner = make_git_runner(
                ancestors={(OLD_SHA, NEW_SHA): 0},
                fail={LINK_SCRIPT, CHECK_SCRIPT},
            )
            with self.assertRaises(common.BotRefusal):
                role.sync_org_shared(
                    root,
                    upstream_commit=NEW_SHA,
                    runner=failing_runner,
                )
            called = [" ".join(argv) for argv, _ in failing_runner.calls]
            self.assertIn(LINK_SCRIPT, called)
            self.assertNotIn(CHECK_SCRIPT, called)


class UnusedDependencyTest(unittest.TestCase):
    def _package(self, root, dependencies, dev_dependencies=None, scripts=None):
        data = {
            "name": "example",
            "dependencies": dependencies,
            "devDependencies": dev_dependencies or {},
            "scripts": scripts or {},
        }
        (Path(root) / "package.json").write_text(json.dumps(data), encoding="utf-8")

    def test_detects_unused_and_respects_dynamic_plugin_and_cli_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._package(
                root,
                {
                    "used-static": "1",
                    "@scope/used-subpath": "1",
                    "used-dynamic": "1",
                    "used-template": "1",
                    "react": "1",
                    "truly-unused": "1",
                },
                {
                    "eslint": "1",
                    "typescript": "1",
                    "vitest": "1",
                    "plugin-used": "1",
                    "@types/node": "1",
                },
                {
                    "lint": "eslint .",
                    "build": "tsc -b",
                    "test": "vitest run",
                },
            )
            files = {
                "src/a.ts": (
                    "import { helper } from 'used-static';\n"
                    "import { feature } from '@scope/used-subpath/feature';\n"
                    "const d = await import('used-dynamic');\n"
                    "const t = await import(`used-template/sub`);\n"
                    "const r = require.resolve('react/jsx-runtime');\n"
                ),
                "eslint.config.js": "export default { plugins: ['plugin-used'] };\n",
            }
            result = role.analyze_unused_dependencies(root, files=files)
            self.assertEqual(result["unused"], ["truly-unused"])
            self.assertEqual(result["dynamic_imports"], [])
            for used in (
                "used-static",
                "@scope/used-subpath",
                "used-dynamic",
                "used-template",
                "react",
                "eslint",
                "typescript",
                "vitest",
                "plugin-used",
            ):
                self.assertIn(used, result["used"], used)
            self.assertIn("@types/node", result["guarded"])
            self.assertEqual(
                role.find_unused_dependencies(root, files=files),
                ["truly-unused"],
            )

    def test_unresolved_dynamic_import_guards_remaining_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._package(
                root,
                {"used-static": "1", "runtime-plugin": "1", "another": "1"},
            )
            files = {
                "src/a.ts": "import 'used-static';\n",
                "src/loader.js": (
                    "export async function load(name) {\n"
                    "  return import(name);\n"
                    "}\n"
                ),
            }
            result = role.analyze_unused_dependencies(root, files=files)
            self.assertEqual(result["unused"], [])
            self.assertEqual(
                result["dynamic_imports"],
                [{"file": "src/loader.js", "expression": "name"}],
            )
            self.assertIn("runtime-plugin", result["guarded"])
            self.assertIn("another", result["guarded"])
            self.assertTrue(
                all(
                    "unresolved-dynamic-import:src/loader.js" in reasons
                    for reasons in result["guarded"].values()
                )
            )

    def test_relative_dynamic_imports_do_not_guard_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._package(
                root,
                {"used-static": "1", "truly-unused": "1"},
            )
            files = {
                "src/i18n.js": (
                    "import 'used-static';\n"
                    "const messages = await import(`./locales/${locale}.js`);\n"
                    "require('./local/' + name);\n"
                )
            }
            result = role.analyze_unused_dependencies(root, files=files)
            self.assertEqual(result["dynamic_imports"], [])
            self.assertEqual(result["unused"], ["truly-unused"])


class TierGraphTest(unittest.TestCase):
    ARCHITECTURE = (
        "# Architecture\n\n"
        "| Tier | Packages |\n"
        "| ---- | -------- |\n"
        "| 1 | helpers, types |\n"
        "| 2 | core |\n"
        "| 3 | ui |\n"
    )

    def _workspace(self, tmp):
        root = write_repo(
            tmp,
            {
                ".llm/context/architecture.md": self.ARCHITECTURE,
                "packages/helpers/package.json": json.dumps(
                    {
                        "name": "@podverse/helpers",
                        "dependencies": {"@podverse/core": "*"},
                    }
                ),
                "packages/core/package.json": json.dumps(
                    {"name": "@podverse/core", "dependencies": {}}
                ),
                "packages/core/src/index.ts": (
                    "import { helper } from '@podverse/helpers';\n"
                    "import { Button } from '@podverse/ui';\n"
                ),
                "packages/ui/package.json": json.dumps(
                    {"name": "@podverse/ui", "dependencies": {"@podverse/core": "*"}}
                ),
                "packages/ui/src/button.ts": "import '@podverse/core';\n",
                "apps/web/package.json": json.dumps(
                    {
                        "name": "@podverse/web",
                        "dependencies": {"@podverse/ui": "*"},
                    }
                ),
                "apps/web/src/index.ts": "import '@podverse/helpers';\n",
            },
        )
        return root

    def test_parse_architecture_tiers(self):
        parsed = role.parse_architecture_tiers(self.ARCHITECTURE)
        self.assertEqual(
            parsed, {"helpers": 1, "types": 1, "core": 2, "ui": 3}
        )

    def test_check_tier_violations_and_route_to_issue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._workspace(tmp)
            violations = role.check_tier_violations(root)
            self.assertEqual(
                violations,
                [
                    {
                        "from": "@podverse/core",
                        "to": "@podverse/ui",
                        "from_tier": 2,
                        "to_tier": 3,
                    },
                    {
                        "from": "@podverse/helpers",
                        "to": "@podverse/core",
                        "from_tier": 1,
                        "to_tier": 2,
                    },
                ],
            )
            graph = role.build_tier_graph(root)
            self.assertEqual(graph["tiers"]["@podverse/web"], 4)
            self.assertEqual(len(graph["violations"]), 2)
            for violation in violations:
                self.assertEqual(
                    role.route_action(
                        "architecture-tier-dependencies",
                        confidence="high",
                        checks_passed=True,
                    ),
                    "issue",
                )
            # Higher-tier app importing lower-tier packages is allowed.
            edges = role.collect_dependency_edges(root)
            self.assertIn(("@podverse/web", "@podverse/ui"), edges)
            self.assertIn(("@podverse/web", "@podverse/helpers"), edges)
            self.assertFalse(
                any(item["from"] == "@podverse/web" for item in violations)
            )


class VerificationRunnerTest(unittest.TestCase):
    FULL_CHECKS = [
        "npm run lint",
        "npm run type-check",
        "npm run build",
        "npm run test",
    ]

    def test_requires_full_categories_for_manifest_or_lockfile_changes(self):
        self.assertEqual(
            role.missing_verification_categories(
                ["package.json", "package-lock.json"], self.FULL_CHECKS
            ),
            [],
        )
        missing = role.missing_verification_categories(
            ["package.json"], ["npm run lint", "npm run test"]
        )
        self.assertEqual(missing, ["build", "type-check"])
        self.assertEqual(
            role.missing_verification_categories(
                ["apps/web/package.json"], ["npm run lint"]
            ),
            ["build", "test", "type-check"],
        )
        self.assertEqual(
            role.missing_verification_categories(
                ["apps/api/src/index.ts"], []
            ),
            [],
        )
        with self.assertRaises(common.BotRefusal):
            role.validate_verification_config(
                ["npm run lint"], ["package.json"]
            )
        with self.assertRaises(common.BotRefusal):
            role.validate_verification_config([], ["docs/guide.md"])

    def test_mobile_verification_requirement(self):
        checks = self.FULL_CHECKS
        self.assertEqual(
            role.missing_verification_categories(
                ["apps/mobile/package-lock.json"], checks
            ),
            ["mobile"],
        )
        self.assertEqual(
            role.missing_verification_categories(
                ["apps/mobile/package-lock.json"],
                checks,
                mobile_verification=True,
            ),
            [],
        )
        mobile_checks = checks + ["npm run test:mobile"]
        self.assertEqual(
            role.missing_verification_categories(
                ["apps/mobile/package-lock.json"], mobile_checks
            ),
            [],
        )

    def test_run_verification_and_failure_routing(self):
        seen = []
        result = role.run_verification(
            "/tmp",
            self.FULL_CHECKS,
            ["package.json", "package-lock.json"],
            runner=lambda command: seen.append(command) or (True, 0),
        )
        self.assertEqual(result, self.FULL_CHECKS)
        self.assertEqual(seen, self.FULL_CHECKS)

        def fail_second(command):
            if command == self.FULL_CHECKS[1]:
                return False, 2
            return True, 0

        with self.assertRaises(common.VerificationFailure) as caught:
            role.run_verification(
                "/tmp",
                self.FULL_CHECKS,
                ["package.json"],
                runner=fail_second,
            )
        self.assertEqual(caught.exception.check_index, 1)
        self.assertEqual(caught.exception.exit_code, 2)

        with self.assertRaises(common.BotRefusal):
            role.run_verification(
                "/tmp",
                ["npm run lint"],
                ["package.json"],
                runner=lambda command: (True, 0),
            )


class PrefilterTest(unittest.TestCase):
    def test_prefilter_returns_unused_dependency_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_repo(
                tmp,
                {
                    "package.json": json.dumps(
                        {
                            "name": "demo",
                            "dependencies": {"left-pad": "^1.0.0"},
                        }
                    )
                },
            )
            result = role.prefilter(root, ["package.json", "README.md"])
        self.assertEqual(result["paths"], ["package.json"])
        self.assertTrue(
            any(
                item["kind"] == "unused-dependencies"
                for item in result["evidence"]
            )
        )

    def test_prefilter_clean_repository_returns_no_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_repo(
                tmp,
                {
                    "package.json": json.dumps(
                        {
                            "name": "demo",
                            "dependencies": {"left-pad": "^1.0.0"},
                        }
                    ),
                    "src/index.js": "require('left-pad');\n",
                },
            )
            result = role.prefilter(root, ["package.json", "src/index.js"])
        self.assertEqual(result["paths"], [])


if __name__ == "__main__":
    unittest.main()
