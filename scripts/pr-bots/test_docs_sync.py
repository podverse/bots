"""Tests for the Docs Sync role plugin."""

import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROLE_PATH = HERE / "roles" / "docs_sync.py"
SPEC = importlib.util.spec_from_file_location("docs_sync_role", ROLE_PATH)
role = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(role)
common = role.common


class GuardrailTest(unittest.TestCase):
    def test_allows_docs_specs_and_env_templates(self):
        for path in (
            "docs/guide.md",
            "README.md",
            "apps/api/openapi.yml",
            "docs/openapi.json",
            ".env.example",
            "packages/helpers/.env.template",
            "infra/k8s/base/app/source/api.env",
        ):
            self.assertTrue(role.is_allowed_path(path), path)

    def test_rejects_runtime_code_secrets_and_migrations(self):
        for path in (
            "apps/api/src/index.ts",
            "packages/helpers/src/config.ts",
            "db/migrations/001.sql",
            ".env",
            "infra/k8s/secrets/api.env",
            "package.json",
            "package-lock.json",
            "AGENTS.md",
            ".agents/skills/x/SKILL.md",
            ".cursor/rules/x.mdc",
            "llm/skills/x/SKILL.md",
        ):
            self.assertFalse(role.is_allowed_path(path), path)

    def test_validate_patch_blocks_runtime_code_and_allows_docs(self):
        self.assertTrue(
            role.validate_patch(
                {"patch": "+docs\n"},
                ["docs/guide.md", ".env.example", "apps/api/openapi.yml"],
            )
        )
        for path in (
            "apps/api/src/routes/items.ts",
            "db/migrations/001.sql",
            ".env",
            "package-lock.json",
        ):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch({"patch": "+change\n"}, [path])
        with self.assertRaises(common.BotRefusal):
            role.validate_patch({"patch": "+change\n"}, [])


class PrecheckTest(unittest.TestCase):
    def test_env_key_diff(self):
        example = "API_PORT=3000\n# COMMENTED=1\nNODE_ENV=development\n"
        config = (
            "const port = process.env.API_PORT;\n"
            "const missing = process.env.NEW_FLAG;\n"
            "const node = env['NODE_ENV'];\n"
        )
        diff = role.env_key_diff(example, config)
        self.assertEqual(diff["missing_from_example"], ["NEW_FLAG"])
        self.assertEqual(diff["extra_in_example"], [])

    def test_env_key_diff_reports_extra_example_key(self):
        diff = role.env_key_diff("A=1\nB=2\n", "process.env.A;\n")
        self.assertEqual(diff["missing_from_example"], [])
        self.assertEqual(diff["extra_in_example"], ["B"])

    def test_markdown_link_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "src").mkdir()
            (root / "src" / "code.ts").write_text("export {};\n", encoding="utf-8")
            (root / "docs" / "ok.md").write_text("# Ok\n", encoding="utf-8")
            (root / "docs" / "guide.md").write_text(
                "# Guide\n"
                "[ok](ok.md)\n"
                "[code](../src/code.ts#L1)\n"
                "[external](https://example.invalid/path)\n"
                "[anchor](#section)\n"
                "[broken](missing.md)\n",
                encoding="utf-8",
            )
            broken = role.check_markdown_links(root, ["docs/guide.md"])
        self.assertEqual(
            broken,
            [{"file": "docs/guide.md", "line": 6, "target": "missing.md"}],
        )

    def test_openapi_route_diff(self):
        spec = (
            "openapi: 3.0.0\n"
            "paths:\n"
            "  /api/v1/items/{id}:\n"
            "    get: {}\n"
            "  /old:\n"
            "    get: {}\n"
            "components:\n"
            "  schemas: {}\n"
        )
        code = (
            "router.get('/api/v1/items/:id', handler);\n"
            "app.post('/api/v1/new-item', handler);\n"
        )
        diff = role.openapi_route_diff(spec, code)
        self.assertEqual(diff["missing_in_spec"], ["/api/v1/new-item"])
        self.assertEqual(diff["extra_in_spec"], ["/old"])

    def test_prompt_requires_guardrails(self):
        self.assertIn("Never modify runtime source code", role.PROMPT)
        self.assertIn("deduped GitHub issue", role.PROMPT)

    def test_prefilter_returns_only_files_with_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "src").mkdir()
            (root / "apps" / "api").mkdir(parents=True)
            (root / "docs" / "guide.md").write_text(
                "# Guide\n[broken](missing.md)\n", encoding="utf-8"
            )
            (root / "docs" / "ok.md").write_text(
                "# Ok\n[external](https://example.invalid)\n", encoding="utf-8"
            )
            (root / ".env.example").write_text("OLD_FLAG=1\n", encoding="utf-8")
            (root / "src" / "config.ts").write_text(
                "const value = process.env.NEW_FLAG;\n", encoding="utf-8"
            )
            (root / "apps" / "api" / "openapi.yml").write_text(
                "paths:\n  /old:\n    get: {}\n", encoding="utf-8"
            )
            (root / "src" / "routes.js").write_text(
                "router.get('/api/v1/new', handler);\n", encoding="utf-8"
            )
            files = [
                "docs/guide.md",
                "docs/ok.md",
                ".env.example",
                "src/config.ts",
                "apps/api/openapi.yml",
                "src/routes.js",
            ]
            result = role.prefilter(root, files)
        self.assertEqual(
            set(result["paths"]),
            {"docs/guide.md", ".env.example", "apps/api/openapi.yml"},
        )
        kinds = {item["kind"] for item in result["evidence"]}
        self.assertEqual(
            kinds, {"broken-link", "env-key-diff", "openapi-route-diff"}
        )

    def test_prefilter_clean_docs_returns_no_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs" / "ok.md").write_text("# Ok\n", encoding="utf-8")
            result = role.prefilter(root, ["docs/ok.md"])
        self.assertEqual(result, {"paths": [], "evidence": []})


if __name__ == "__main__":
    unittest.main()
