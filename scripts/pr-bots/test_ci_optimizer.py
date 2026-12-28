"""Tests for the CI Optimizer role plugin."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
ROLE_PATH = HERE / "roles" / "ci_optimizer.py"
SPEC = importlib.util.spec_from_file_location("ci_optimizer_role", ROLE_PATH)
role = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(role)
common = role.common

PINNED = "0123456789abcdef0123456789abcdef01234567"


class ProtectedWorkflowTest(unittest.TestCase):
    def test_protected_workflow_names_and_content(self):
        for path in (
            ".github/workflows/deploy-prod.yml",
            ".github/workflows/release.yaml",
            ".github/workflows/staging-deploy.yml",
            ".github/workflows/oidc-auth.yml",
            ".github/workflows/openbao-role.yml",
            ".github/workflows/tailscale-wif.yml",
        ):
            self.assertTrue(role.is_protected_workflow(path), path)
            self.assertFalse(role.is_allowed_path(path), path)

        normal = ".github/workflows/ci.yml"
        self.assertFalse(role.is_protected_workflow(normal))
        self.assertTrue(role.is_allowed_path(normal))

        protected_contents = (
            "permissions:\n  id-token: write\n  contents: read\n",
            "steps:\n  - run: bao kv get secret/bots/runner\n",
            "steps:\n  - uses: tailscale/github-action@0123456789abcdef0123456789abcdef01234567\n",
            "steps:\n  - uses: google-github-actions/auth@0123456789abcdef0123456789abcdef01234567\n",
            "jobs:\n  ship:\n    environment: production\n",
        )
        for content in protected_contents:
            self.assertTrue(
                role.is_protected_workflow(normal, content), content
            )
        self.assertFalse(
            role.is_protected_workflow(
                normal,
                "jobs:\n  test:\n    runs-on: ubuntu-latest\n",
            )
        )

    def test_allowed_and_denied_paths(self):
        for path in (
            ".github/workflows/ci.yml",
            "Dockerfile",
            "apps/api/Dockerfile.prod",
            "services/web/Containerfile",
            ".dockerignore",
            "jest.config.js",
            "apps/web/playwright.config.ts",
            "pytest.ini",
            ".maestro/checkout.yaml",
            "apps/mobile/maestro/login.yml",
        ):
            self.assertTrue(role.is_allowed_path(path), path)
        for path in (
            "src/index.ts",
            "package.json",
            "package-lock.json",
            "db/migrations/001.sql",
            ".env",
            ".env.example",
            "secrets/app.yaml",
            "infra/k8s/base/app/deployment.yaml",
            "scripts/deploy.sh",
            ".github/workflows/deploy.yml",
        ):
            self.assertFalse(role.is_allowed_path(path), path)

    def test_validate_patch_blocks_protected_oidc_and_deploy_workflows(self):
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(
                {"patch": "+# tweak\n"},
                [".github/workflows/deploy-prod.yml"],
            )
        for patch in (
            "+      id-token: write\n",
            "+      run: bao kv get secret/bots/runner\n",
            "+      uses: google-github-actions/auth@" + PINNED + "\n",
            "+    environment: staging\n",
        ):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch(
                    {"patch": patch}, [".github/workflows/ci.yml"]
                )

    def test_route_action_sends_protected_workflows_to_issue(self):
        self.assertEqual(
            role.route_action(
                "high", checks_passed=True, protected_workflow=True
            ),
            "issue",
        )


class ShaPinTest(unittest.TestCase):
    def test_find_unpinned_actions(self):
        text = (
            "steps:\n"
            "  - uses: actions/checkout@v4\n"
            "  - uses: actions/setup-node@main\n"
            "  - uses: actions/cache@abc123\n"
            "  - uses: owner/action\n"
            "  - uses: actions/upload-artifact@" + PINNED + "\n"
            "  - uses: ./.github/actions/local\n"
            "  - uses: docker://alpine:3.20\n"
            "  # - uses: ignored/comment@v1\n"
        )
        unpinned = role.find_unpinned_actions(text)
        self.assertEqual(
            [item["uses"] for item in unpinned],
            [
                "actions/checkout@v4",
                "actions/setup-node@main",
                "actions/cache@abc123",
                "owner/action",
            ],
        )

    def test_validate_patch_enforces_full_sha_on_workflow_edits(self):
        pinned_patch = (
            "@@ -1,2 +1,3 @@\n"
            " jobs:\n"
            "+  # pin actions\n"
            "   steps:\n"
            "     - uses: actions/checkout@" + PINNED + "\n"
        )
        self.assertTrue(
            role.validate_patch(
                {"patch": pinned_patch}, [".github/workflows/ci.yml"]
            )
        )
        for patch in (
            "+      - uses: actions/checkout@v4\n",
            "+      - uses: actions/setup-node@" + PINNED[:12] + "\n",
            "       - uses: actions/checkout@v4\n",
        ):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch(
                    {"patch": patch}, [".github/workflows/ci.yml"]
                )

    def test_validate_workflow_text_reports_unpinned_action(self):
        errors = role.validate_workflow_text(
            ".github/workflows/ci.yml",
            "steps:\n  - uses: actions/checkout@v4\n",
        )
        self.assertEqual([item["rule"] for item in errors], ["unpinned-action"])


class AntiPatternTest(unittest.TestCase):
    def test_workflow_hygiene_antipatterns(self):
        workflow = (
            "name: ci\n"
            "on:\n"
            "  pull_request:\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/checkout@" + PINNED + "\n"
            "      - uses: actions/setup-node@" + PINNED + "\n"
            "      - uses: actions/checkout@" + PINNED + "\n"
            "      - run: pnpm install --frozen-lockfile\n"
            "      - run: pnpm install --frozen-lockfile\n"
            "      - run: sleep 30\n"
            "        retries: 4\n"
            "        paths: **/*.md\n"
        )
        rules = {item["rule"] for item in role.scan_text(".github/workflows/ci.yml", workflow)}
        self.assertIn("missing-pr-concurrency", rules)
        self.assertIn("missing-dependency-cache", rules)
        self.assertIn("redundant-checkout", rules)
        self.assertIn("redundant-install", rules)
        self.assertIn("arbitrary-sleep", rules)
        self.assertIn("excessive-ci-retries", rules)
        self.assertIn("unquoted-star-yaml", rules)

        clean = (
            "name: ci\n"
            "on:\n"
            "  pull_request:\n"
            "concurrency:\n"
            "  group: ci-${{ github.ref }}\n"
            "  cancel-in-progress: true\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/checkout@" + PINNED + "\n"
            "      - uses: actions/setup-node@" + PINNED + "\n"
            "        with:\n"
            "          cache: pnpm\n"
            "      - run: pnpm install --frozen-lockfile\n"
        )
        self.assertEqual(role.scan_text(".github/workflows/ci.yml", clean), [])

    def test_test_config_timeouts_sleeps_and_retries(self):
        config = (
            "module.exports = {\n"
            "  retries: 4,\n"
            "  testTimeout: 30000,\n"
            "  // documented slow integration test\n"
            "  timeout: 45000,\n"
            "  async setup() {\n"
            "    await page.waitForTimeout(5000);\n"
            "  },\n"
            "};\n"
        )
        findings = role.scan_text("apps/web/playwright.config.ts", config)
        rules = [item["rule"] for item in findings]
        self.assertEqual(rules.count("timeout-requires-documentation"), 1)
        self.assertIn("excessive-ci-retries", rules)
        self.assertIn("arbitrary-sleep", rules)

    def test_maestro_timeout_ladder_detection(self):
        flow = (
            "appId: com.example.app\n"
            "---\n"
            "- extendedWaitUntil:\n"
            "    visible: \"Welcome\"\n"
            "    timeout: 60000\n"
            "- tapOn:\n"
            "    text: \"Continue\"\n"
            "    optional: true\n"
            "    timeout: ${TIMEOUT_LONG}\n"
        )
        rules = {
            item["rule"]
            for item in role.scan_text(".maestro/onboarding.yaml", flow)
        }
        self.assertIn("maestro-hardcoded-timeout", rules)
        self.assertIn("maestro-optional-wait", rules)

        shared = (
            "appId: com.example.app\n"
            "---\n"
            "- extendedWaitUntil:\n"
            "    visible: \"Welcome\"\n"
            "    timeout: ${TIMEOUT_LONG}\n"
        )
        self.assertEqual(
            role.scan_text(".maestro/onboarding.yaml", shared), []
        )

    def test_docker_antipatterns_and_workspace_copy_parity(self):
        dockerfile = (
            "FROM node:20 AS builder\n"
            "WORKDIR /app\n"
            "COPY . .\n"
            "RUN npm ci\n"
            "FROM node:20 AS runtime\n"
            "WORKDIR /app\n"
            "COPY --from=builder /app/packages/api ./packages/api\n"
        )
        rules = {
            item["rule"]
            for item in role.scan_text("Dockerfile", dockerfile)
        }
        self.assertIn("docker-copy-all-before-install", rules)

        missing = role.missing_workspace_copies(
            "Dockerfile",
            dockerfile,
            ["packages/api", "packages/web"],
        )
        self.assertEqual(
            [item["rule"] for item in missing],
            ["missing-runtime-workspace-copy"],
        )
        self.assertIn("packages/web", missing[0]["detail"])

        whole_app = (
            "FROM node:20 AS builder\n"
            "WORKDIR /app\n"
            "FROM node:20 AS runtime\n"
            "COPY --from=builder /app /app\n"
        )
        self.assertEqual(
            role.missing_workspace_copies(
                "Dockerfile", whole_app, ["packages/api", "packages/web"]
            ),
            [],
        )

    def test_scan_repository_reports_dockerignore_and_workspace_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "packages" / "api").mkdir(parents=True)
            (root / "packages" / "web").mkdir(parents=True)
            (root / "package.json").write_text(
                '{"workspaces": ["packages/*"]}\n', encoding="utf-8"
            )
            (root / "packages" / "api" / "package.json").write_text(
                "{}\n", encoding="utf-8"
            )
            (root / "packages" / "web" / "package.json").write_text(
                "{}\n", encoding="utf-8"
            )
            (root / "Dockerfile").write_text(
                "FROM node:20 AS builder\n"
                "WORKDIR /app\n"
                "COPY . .\n"
                "RUN npm ci\n"
                "FROM node:20 AS runtime\n"
                "COPY --from=builder /app/packages/api ./packages/api\n",
                encoding="utf-8",
            )
            (root / ".dockerignore").write_text(
                ".git\nnode_modules\n", encoding="utf-8"
            )
            findings = role.scan_repository(root)
        rules = {item["rule"] for item in findings}
        self.assertIn("missing-runtime-workspace-copy", rules)
        self.assertIn("docker-copy-all-before-install", rules)
        self.assertNotIn("missing-dockerignore", rules)
        self.assertNotIn("incomplete-dockerignore", rules)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Dockerfile").write_text(
                "FROM node:20\nCOPY app.js /app.js\n", encoding="utf-8"
            )
            findings = role.scan_repository(root)
        self.assertEqual(
            [item["rule"] for item in findings], ["missing-dockerignore"]
        )


class GateGuardrailTest(unittest.TestCase):
    def test_validate_patch_blocks_gate_weakening(self):
        added_patterns = (
            "+test.skip('checkout', () => {});\n",
            "+it.skip('works', () => {});\n",
            "+pytest.mark.skip\n",
            "+      continue-on-error: true\n",
            "+      if: false\n",
            "+      run: npm test || true\n",
            "+// eslint-disable-next-line\n",
            "+// @ts-ignore\n",
            "+      run: jest --passWithNoTests\n",
            "+      run: npm test -- --skip\n",
            "+      run: npm audit --no-audit\n",
        )
        for patch in added_patterns:
            with self.assertRaises(common.BotRefusal):
                role.validate_patch({"patch": patch}, ["jest.config.js"])

    def test_validate_patch_blocks_removed_assertions_and_gates(self):
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(
                {"patch": "-expect(value).toBe(1);\n"},
                ["jest.config.js"],
            )
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(
                {"patch": "-      - run: npm test\n"},
                [
                    ".github/workflows/ci.yml",
                ],
            )
        moved = (
            "-      - run: npm test\n"
            "+      - run: npm test\n"
        )
        self.assertTrue(
            role.validate_patch(
                {"patch": moved}, [".github/workflows/ci.yml"]
            )
        )

    def test_validate_patch_limits_and_clean_patch(self):
        self.assertTrue(
            role.validate_patch(
                {"patch": "+  run: echo ok\n"}, ["Dockerfile"]
            )
        )
        too_many = ["Dockerfile." + str(index) for index in range(9)]
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+x\n"}, too_many)
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+x\n"}, [])
        for path in (
            "src/app.ts",
            "package.json",
            "package-lock.json",
            "db/migrations/001.sql",
            ".env",
        ):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch({"patch": "+x\n"}, [path])


class ValidationTest(unittest.TestCase):
    def test_validate_yaml_text_catches_tabs_and_unquoted_star(self):
        errors = role.validate_yaml_text(
            "jobs:\n\tbuild:\n  paths: **/*.md\n", path="ci.yml"
        )
        rules = [item["rule"] for item in errors]
        self.assertEqual(
            rules, ["yaml-tab-indentation", "unquoted-star-yaml"]
        )

    def test_validate_repository_workflows_invokes_actionlint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflows = root / ".github" / "workflows"
            workflows.mkdir(parents=True)
            (workflows / "ci.yml").write_text(
                "on:\n  pull_request:\n"
                "jobs:\n  test:\n    steps:\n"
                "      - uses: actions/checkout@" + PINNED + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(role.shutil, "which", return_value=None):
                unavailable = role.validate_repository_workflows(root)
            self.assertTrue(unavailable["ok"])
            self.assertTrue(unavailable["actionlint"]["skipped"])

            runner = mock.Mock(
                return_value=SimpleNamespace(
                    returncode=0, stdout="", stderr=""
                )
            )
            result = role.validate_repository_workflows(
                root,
                actionlint_runner=runner,
                actionlint_binary="actionlint",
            )
            self.assertTrue(result["ok"])
            runner.assert_called_once()

            failing = mock.Mock(
                return_value=SimpleNamespace(
                    returncode=1, stdout="bad workflow", stderr=""
                )
            )
            failed = role.validate_repository_workflows(
                root,
                actionlint_runner=failing,
                actionlint_binary="actionlint",
            )
            self.assertFalse(failed["ok"])
            self.assertIn("bad workflow", failed["actionlint"]["output"])

    def test_validate_repository_workflows_reports_unpinned_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflows = root / ".github" / "workflows"
            workflows.mkdir(parents=True)
            (workflows / "ci.yml").write_text(
                "jobs:\n  test:\n    steps:\n"
                "      - uses: actions/checkout@v4\n",
                encoding="utf-8",
            )
            result = role.validate_repository_workflows(
                root, actionlint_binary="actionlint"
            )
        self.assertFalse(result["ok"])
        self.assertEqual(
            [item["rule"] for item in result["yaml_errors"]],
            ["unpinned-action"],
        )


class RoutePromptTest(unittest.TestCase):
    def test_route_action(self):
        self.assertEqual(role.route_action("high", checks_passed=True), "pr")
        self.assertEqual(role.route_action("high", checks_passed=False), "issue")
        self.assertEqual(
            role.route_action(
                "high", checks_passed=True, operator_choice=True
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action(
                "high", checks_passed=True, large_restructure=True
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action(
                "high", checks_passed=True, weakens_gate=True
            ),
            "issue",
        )
        self.assertEqual(role.route_action("low", checks_passed=True), "skip")
        self.assertEqual(role.route_action("high", sensitive=True), "private")

    def test_prompt_requires_guardrails(self):
        self.assertIn("Never weaken test assertions", role.PROMPT)
        self.assertIn("40-character", role.PROMPT)
        self.assertIn("commit SHA", role.PROMPT)
        self.assertIn("OpenBao", role.PROMPT)
        self.assertIn("ready-for-review", role.PROMPT)
        self.assertIn("deduped GitHub issue", role.PROMPT)

    def test_prefilter_returns_only_flagged_ci_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / "src").mkdir()
            (root / ".github" / "workflows" / "ci.yml").write_text(
                "on:\n  pull_request:\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
                encoding="utf-8",
            )
            (root / "src" / "ok.py").write_text("print('ok')\n", encoding="utf-8")
            result = role.prefilter(
                root, [".github/workflows/ci.yml", "src/ok.py"]
            )
            self.assertEqual(result["paths"], [".github/workflows/ci.yml"])
            rules = {item["rule"] for item in result["evidence"]}
            self.assertIn("missing-pr-concurrency", rules)
            self.assertEqual(role.prefilter(root, [])["paths"], [])

    def test_prefilter_clean_config_and_missing_dockerignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "jest.config.js").write_text(
                "module.exports = {};\n", encoding="utf-8"
            )
            self.assertEqual(role.prefilter(root, ["jest.config.js"])["paths"], [])
            (root / "Dockerfile").write_text(
                "FROM node:20\nCOPY . /app\nRUN npm ci\n", encoding="utf-8"
            )
            result = role.prefilter(root, ["Dockerfile"])
            self.assertEqual(result["paths"], ["Dockerfile"])
            self.assertTrue(
                any(
                    item["path"] == ".dockerignore"
                    for item in result["evidence"]
                )
            )


if __name__ == "__main__":
    unittest.main()
