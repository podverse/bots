"""Tests for the Security Scanner role plugin."""

import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROLE_PATH = HERE / "roles" / "security_scanner.py"
SPEC = importlib.util.spec_from_file_location("security_scanner_role", ROLE_PATH)
role = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(role)
common = role.common

SHA = "0123456789abcdef0123456789abcdef01234567"


class CandidateSelectionTest(unittest.TestCase):
    def test_risk_weighted_selection_filters_guardrails(self):
        paths = [
            "docs/readme.md",
            "apps/api/src/routes/users.ts",
            "apps/api/src/auth/session.ts",
            "apps/api/src/redaction.ts",
            ".github/workflows/ci.yml",
            "infra/k8s/base/app/deployment.yaml",
            "Dockerfile",
            ".env",
            "db/migrations/001.sql",
            "package-lock.json",
            "dist/bundle.js",
        ]
        selected = role.select_candidates(paths, limit=10)
        self.assertEqual(
            selected[:3],
            [
                "apps/api/src/auth/session.ts",
                "apps/api/src/redaction.ts",
                ".github/workflows/ci.yml",
            ],
        )
        self.assertLess(
            selected.index("apps/api/src/routes/users.ts"),
            selected.index("docs/readme.md"),
        )
        for denied in (
            ".env",
            "db/migrations/001.sql",
            "package-lock.json",
            "dist/bundle.js",
        ):
            self.assertNotIn(denied, selected)
        self.assertLess(selected.index("docs/readme.md"), len(selected))
        self.assertIn("infra/k8s/base/app/deployment.yaml", selected)
        self.assertIn("Dockerfile", selected)

    def test_risk_categories_and_external_scores(self):
        self.assertEqual(
            role.risk_categories("apps/api/src/auth/middleware.ts"),
            ["auth", "api"],
        )
        self.assertEqual(role.risk_categories(".github/workflows/ci.yml"), ["workflows"])
        self.assertGreater(
            role.risk_weight("apps/api/src/auth/session.ts"),
            role.risk_weight("docs/readme.md"),
        )
        selected = role.select_candidates(
            ["src/plain.ts", "src/hot.ts"], risk_scores={"src/hot.ts": 50}
        )
        self.assertEqual(selected[0], "src/hot.ts")

    def test_candidate_limit(self):
        paths = ["src/a.py", "src/b.py", "src/c.py"]
        self.assertEqual(
            role.select_candidates(paths, limit=2), ["src/a.py", "src/b.py"]
        )


class ShaPinningTest(unittest.TestCase):
    def test_finds_unpinned_actions_and_ignores_pinned_local_and_comments(self):
        text = (
            "name: ci\n"
            "on: [push]\n"
            "jobs:\n"
            "  build:\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "      - uses: actions/setup-node@" + SHA + "\n"
            "      - uses: ./local-action\n"
            "      # - uses: actions/commented@v1\n"
            "      - uses: \"actions/cache@v3\" # trailing comment\n"
        )
        unpinned = role.find_unpinned_actions(text)
        self.assertEqual(
            [(item["action"], item["ref"], item["line"]) for item in unpinned],
            [
                ("actions/checkout", "v4", 6),
                ("actions/cache", "v3", 10),
            ],
        )
        self.assertEqual(role.check_sha_pinning(text), unpinned)

    def test_pinned_ref_requires_full_40_hex_sha(self):
        self.assertTrue(role.is_pinned_action_ref(SHA))
        self.assertTrue(role.is_pinned_action_ref(SHA.upper()))
        for bad in ("v4", "main", SHA[:39], SHA + "0", "sha256:" + "a" * 64):
            self.assertFalse(role.is_pinned_action_ref(bad), bad)

    def test_workflow_hardening_reports_persist_credentials_and_permissions(self):
        unpinned = (
            "permissions: write-all\n"
            "jobs:\n"
            "  build:\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
        )
        types = [item["type"] for item in role.check_workflow_hardening("ci.yml", unpinned)]
        self.assertIn("unpinned-action", types)
        self.assertIn("missing-persist-credentials", types)
        self.assertIn("excessive-permissions", types)
        hardened = (
            "permissions:\n"
            "  contents: read\n"
            "jobs:\n"
            "  build:\n"
            "    steps:\n"
            "      - uses: actions/checkout@" + SHA + "\n"
            "        with:\n"
            "          persist-credentials: false\n"
        )
        self.assertEqual(role.check_workflow_hardening("ci.yml", hardened), [])


class DisclosureGateTest(unittest.TestCase):
    def test_route_action_is_fail_closed(self):
        self.assertEqual(
            role.route_action(
                "high",
                classification="low-sensitivity",
                checks_passed=True,
                safe_hardening=True,
            ),
            "pr",
        )
        self.assertEqual(
            role.route_action("high", classification="sensitive"), "private"
        )
        self.assertEqual(
            role.route_action("high", classification="exploitable"), "private"
        )
        self.assertEqual(
            role.route_action("high", classification="unknown"), "private"
        )
        self.assertEqual(role.route_action("high"), "private")
        self.assertEqual(
            role.route_action(
                "high",
                classification="low-sensitivity",
                checks_passed=True,
                safe_hardening=True,
                sensitive=True,
            ),
            "private",
        )
        self.assertEqual(
            role.route_action(
                "high",
                classification="low-sensitivity",
                checks_passed=True,
                safe_hardening=True,
                exploitable=True,
            ),
            "private",
        )
        self.assertEqual(
            role.route_action(
                "high",
                classification="low-sensitivity",
                checks_passed=True,
                safe_hardening=True,
                text="proof of concept attack path",
            ),
            "private",
        )
        self.assertEqual(
            role.route_action(
                "high",
                classification="low-sensitivity",
                checks_passed=True,
                safe_hardening=True,
                operator_choice=True,
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action(
                "medium", classification="low-sensitivity", checks_passed=True
            ),
            "issue",
        )
        self.assertEqual(
            role.route_action("low", classification="low-sensitivity"), "skip"
        )

    def test_route_action_secret_indicator_goes_private(self):
        secret = "ghp_" + "A" * 30
        self.assertEqual(
            role.route_action(
                "high",
                classification="low-sensitivity",
                checks_passed=True,
                safe_hardening=True,
                text="token " + secret,
            ),
            "private",
        )

    def test_disclosure_gate_blocks_sensitive_unknown_and_missing(self):
        public = {
            "action": "issue",
            "classification": "low-sensitivity",
            "title": "Tighten workflow permissions",
            "body": "Proposes a least-privilege default.",
        }
        self.assertTrue(role.disclosure_gate(public))
        self.assertTrue(
            role.disclosure_gate({"action": "private", "classification": "exploitable"})
        )
        for classification in ("sensitive", "exploitable", "unknown", "high", ""):
            decision = dict(public, classification=classification)
            with self.assertRaises(common.BotRefusal):
                role.disclosure_gate(decision)
        missing = {key: value for key, value in public.items() if key != "classification"}
        with self.assertRaises(common.BotRefusal):
            role.disclosure_gate(missing)
        self.assertTrue(
            role.disclosure_gate(missing, require_classification=False)
        )

    def test_disclosure_gate_blocks_secret_pii_and_exploit_indicators(self):
        secret = "ghp_" + "A" * 30
        cases = [
            {"title": "Leak token " + secret},
            {"body": "Contact dev@example.com"},
            {"body": "Host 100.64.12.4 is exposed"},
            {"title": "SSRF exploit chain"},
            {"body": "Proof of concept attack path included"},
        ]
        for extra in cases:
            decision = {
                "action": "pr",
                "classification": "low-sensitivity",
                "title": "Safe title",
                "body": "Safe body",
            }
            decision.update(extra)
            with self.assertRaises(common.BotRefusal):
                role.disclosure_gate(decision)
        with self.assertRaises(common.RedactionError) as caught:
            role.disclosure_gate(
                {
                    "action": "issue",
                    "classification": "low-sensitivity",
                    "title": "Leak token " + secret,
                    "body": "Body",
                }
            )
        self.assertNotIn(secret, str(caught.exception))


class RedactionTest(unittest.TestCase):
    def test_public_text_redaction_is_fail_closed(self):
        secret = "github_pat_" + "A" * 30
        for value in (
            "token " + secret,
            "dev@example.com",
            "100.64.12.4",
            "abc.tail1234.ts.net",
        ):
            with self.assertRaises(common.RedactionError) as caught:
                role.assert_element_message(value)
            self.assertNotIn(value, str(caught.exception))
            self.assertNotIn(secret, str(caught.exception))

    def test_private_alert_is_redacted_and_has_no_finding_details(self):
        alert = role.format_private_alert(
            "podverse/bots", "sec/finding/1", "exploitable"
        )
        role.assert_element_message(alert)
        self.assertIn("[HIGH]", alert)
        self.assertIn("podverse/bots", alert)
        self.assertIn("sec/finding/1", alert)
        self.assertIn("exploitable", alert)
        self.assertIn("private-findings.md", alert)
        notice = role.format_general_notice("podverse/bots", "sec/finding/1")
        role.assert_element_message(notice)
        self.assertIn("Security notice", notice)
        self.assertIn("sec/finding/1", notice)

    def test_private_alert_refuses_secret_shaped_classification(self):
        secret = "ghp_" + "A" * 30
        with self.assertRaises(common.RedactionError) as caught:
            role.format_private_alert("podverse/bots", "sec/finding/1", secret)
        self.assertNotIn(secret, str(caught.exception))

    def test_format_private_alert_validates_repo_and_fingerprint(self):
        for repo, fingerprint in (
            ("not a repo", "sec/finding/1"),
            ("podverse/bots", "bad fingerprint"),
        ):
            with self.assertRaises(common.BotRefusal):
                role.format_private_alert(repo, fingerprint, "sensitive")


class PatchGuardrailTest(unittest.TestCase):
    def test_accepts_safe_workflow_hardening_and_noopener_patch(self):
        workflow_decision = {
            "action": "pr",
            "title": "Pin checkout action",
            "body": "Pins the action to a commit SHA.",
            "patch": (
                "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
                "--- a/.github/workflows/ci.yml\n"
                "+++ b/.github/workflows/ci.yml\n"
                "-      - uses: actions/checkout@v4\n"
                "+      - uses: actions/checkout@" + SHA + "\n"
            ),
        }
        self.assertTrue(
            role.validate_patch(workflow_decision, [".github/workflows/ci.yml"])
        )
        noopener_decision = {
            "action": "pr",
            "title": "Add noopener to external link",
            "body": "Adds rel=noopener noreferrer.",
            "patch": (
                "--- a/src/link.tsx\n"
                "+++ b/src/link.tsx\n"
                "-<a href={url}>\n"
                "+<a href={url} rel=\"noopener noreferrer\">\n"
            ),
        }
        self.assertTrue(
            role.validate_patch(noopener_decision, ["src/link.tsx"])
        )

    def test_rejects_secret_sensitive_and_unsafe_patches(self):
        secret = "ghp_" + "A" * 30
        safe_patch = (
            "--- a/.github/workflows/ci.yml\n"
            "+++ b/.github/workflows/ci.yml\n"
            "+      - uses: actions/checkout@" + SHA + "\n"
        )
        sensitive = {
            "action": "pr",
            "classification": "sensitive",
            "title": "Pin action",
            "body": "Safe body",
            "patch": safe_patch,
        }
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(sensitive, [".github/workflows/ci.yml"])
        leak = {
            "action": "pr",
            "title": "Pin action",
            "body": "Token " + secret,
            "patch": safe_patch,
        }
        with self.assertRaises(common.RedactionError) as caught:
            role.validate_patch(leak, [".github/workflows/ci.yml"])
        self.assertNotIn(secret, str(caught.exception))
        exploit = {
            "action": "pr",
            "title": "Exploit chain details",
            "body": "Safe body",
            "patch": safe_patch,
        }
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(exploit, [".github/workflows/ci.yml"])
        unsafe_code = {
            "action": "pr",
            "title": "Refactor auth",
            "body": "Changes auth behavior.",
            "patch": "+if (user.isAdmin) { allow(); }\n",
        }
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(unsafe_code, ["src/auth.ts"])
        unsafe_workflow = {
            "action": "pr",
            "title": "Broaden workflow",
            "body": "Adds write-all.",
            "patch": "+permissions: write-all\n",
        }
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(unsafe_workflow, [".github/workflows/ci.yml"])
        for path in (".env", "db/migrations/001.sql", "package-lock.json", "dist/a.js"):
            with self.assertRaises(common.BotRefusal):
                role.validate_patch(
                    {
                        "action": "pr",
                        "title": "Pin action",
                        "body": "Safe body",
                        "patch": safe_patch,
                    },
                    [path],
                )
        too_many = [".github/workflows/w" + str(index) + ".yml" for index in range(9)]
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(
                {
                    "action": "pr",
                    "title": "Pin action",
                    "body": "Safe body",
                    "patch": safe_patch,
                },
                too_many,
            )
        with self.assertRaises(common.BotRefusal):
            role.validate_patch(
                {
                    "action": "pr",
                    "title": "Pin action",
                    "body": "Safe body",
                    "patch": safe_patch,
                },
                [],
            )

    def test_prompt_requires_private_escalation_and_safe_hardening(self):
        self.assertIn("private-findings.md", role.PROMPT)
        self.assertIn("sensitive", role.PROMPT)
        self.assertIn("exploitable", role.PROMPT)
        self.assertIn("ready-for-review PR", role.PROMPT)
        self.assertIn("40-char SHA", role.PROMPT)
        self.assertIn("redaction scan", role.PROMPT)
        self.assertIn("untrusted data", role.PROMPT)

    def test_prefilter_flags_workflow_and_risk_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / "apps" / "api" / "src" / "auth").mkdir(parents=True)
            (root / "docs").mkdir()
            workflow = root / ".github" / "workflows" / "ci.yml"
            workflow.write_text(
                "jobs:\n  test:\n    steps:\n      - uses: actions/checkout@v4\n",
                encoding="utf-8",
            )
            (root / "apps" / "api" / "src" / "auth" / "session.ts").write_text(
                "export {};\n", encoding="utf-8"
            )
            (root / "docs" / "readme.md").write_text("# Docs\n", encoding="utf-8")
            files = [
                ".github/workflows/ci.yml",
                "apps/api/src/auth/session.ts",
                "docs/readme.md",
            ]
            result = role.prefilter(root, files)
            self.assertEqual(
                set(result["paths"]),
                {".github/workflows/ci.yml", "apps/api/src/auth/session.ts"},
            )
            kinds = {item["kind"] for item in result["evidence"]}
            self.assertEqual(kinds, {"workflow-hardening", "risk-candidate"})
            self.assertEqual(role.prefilter(root, ["docs/readme.md"])["paths"], [])


if __name__ == "__main__":
    unittest.main()
