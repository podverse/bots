"""Tests for shared PR-bot helpers."""

import base64
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

COMMON_PATH = Path(__file__).with_name("pr_bot_common.py")
SPEC = importlib.util.spec_from_file_location("pr_bot_common", COMMON_PATH)
common = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(common)


class SiteAndStateTest(unittest.TestCase):
    def test_example_site_loads_and_routes_spaces(self):
        root = Path(__file__).resolve().parents[2]
        site = common.load_site(root / "docs" / "pr-bot-site.example.json")
        self.assertEqual(len(site["repositories"]), 9)
        self.assertEqual(common.profile_for("metaboost", "code-cleaner"), "metaboost-code-cleaner")
        self.assertEqual(common.room_for("podverse", "security-scanner"), "Security Scanner")
        self.assertEqual(common.space_for_repo("podverse/metaboost"), "metaboost")
        self.assertEqual(common.space_for_repo("podverse/bots"), "podverse")
        for removed in ("v4v-io/v4v.io", "v4v-io/metaboost-registry", "v4v-io/metaboost.cc"):
            with self.assertRaises(common.BotRefusal):
                common.space_for_repo(removed)

    def test_site_rejects_misrouted_repo_and_missing_checks(self):
        root = Path(__file__).resolve().parents[2]
        data = json.loads((root / "docs" / "pr-bot-site.example.json").read_text())
        bad = json.loads(json.dumps(data))
        for item in bad["repositories"]:
            if item["repo"] == "podverse/metaboost":
                item["space"] = "podverse"
        with self.assertRaises(common.BotRefusal):
            common.validate_site(bad)
        no_checks = json.loads(json.dumps(data))
        no_checks["repositories"][0]["checks"] = []
        with self.assertRaises(common.BotRefusal):
            common.validate_site(no_checks)
        private_repo = json.loads(json.dumps(data))
        private_repo["repositories"][0]["public"] = False
        common.validate_site(private_repo)
        unknown_repo = json.loads(json.dumps(data))
        unknown_repo["repositories"][0]["repo"] = "podverse/not-enrolled"
        with self.assertRaises(common.BotRefusal):
            common.validate_site(unknown_repo)
        self.assertEqual(common.space_for_repo("podverse/k.podcastdj.com"), "podverse")
        self.assertEqual(common.space_for_repo("podverse/pv-nixos-flake"), "podverse")

    def test_site_model_must_be_an_approved_policy_model(self):
        root = Path(__file__).resolve().parents[2]
        data = json.loads((root / "docs" / "pr-bot-site.example.json").read_text())
        for approved in ("opencode-go/deepseek-v4.1-flash", "opencode-go/hy4-flash"):
            accepted = json.loads(json.dumps(data))
            accepted["model"] = approved
            self.assertEqual(common.validate_site(accepted)["model"], approved)
        for bad in (
            "opencode-go/deepseek-v4.1-flash-fast",
            "opencode-go/deepseek-v4.1-flash-ultra-fast",
            "opencode-go/deepseek-v4.1-flash#fast",
            "opencode/deepseek-v4.1-flash",
            "opencode-go/expensive-model",
        ):
            rejected = json.loads(json.dumps(data))
            rejected["model"] = bad
            with self.assertRaises(common.BotRefusal):
                common.validate_site(rejected)

    def test_every_role_has_a_policy_model_and_supported_reasoning(self):
        self.assertEqual(set(common.ROLE_MODEL_POLICY), set(common.ROLES))
        for role in common.ROLES:
            model, reasoning = common.role_model_policy(role)
            provider, model_id = model.split("/", 1)
            self.assertEqual(provider, common.PROVIDER)
            self.assertIn(model_id, common.model_policy.APPROVED_MODELS)
            self.assertIn(
                reasoning, common.model_policy.APPROVED_MODELS[model_id]["reasoning"]
            )

    def test_role_model_mapping_matches_master_plan(self):
        self.assertEqual(
            common.role_model_policy("code-cleaner"),
            ("opencode-go/deepseek-v4.1-flash", "low"),
        )
        self.assertEqual(
            common.role_model_policy("docs-sync"),
            ("opencode-go/deepseek-v4.1-flash", "low"),
        )
        self.assertEqual(
            common.role_model_policy("guidance-auditor"),
            ("opencode-go/deepseek-v4.1-flash", "low"),
        )
        for role in (
            "dep-hygiene",
            "ci-optimizer",
            "test-gaps",
            "security-scanner",
            "architecture-drift",
        ):
            self.assertEqual(
                common.role_model_policy(role),
                ("opencode-go/deepseek-v4.1-flash", "high"),
            )
        with self.assertRaises(common.BotRefusal):
            common.role_model_policy("unknown-role")

    def test_model_skip_records_only_safe_reason(self):
        state = common.default_state()
        common.record_model_skip(
            state,
            "podverse/bots",
            "code-cleaner",
            "podverse-code-cleaner",
            "usage-weekly",
            now=50,
        )
        self.assertEqual(
            state["last_model_skip"],
            {
                "at": 50,
                "repo": "podverse/bots",
                "role": "code-cleaner",
                "profile": "podverse-code-cleaner",
                "reason": "usage-weekly",
            },
        )
        common.record_model_skip(
            state,
            "podverse/bots",
            "code-cleaner",
            "podverse-code-cleaner",
            "secret value should not be stored",
            now=51,
        )
        self.assertEqual(state["last_model_skip"]["reason"], "policy-error")
        self.assertNotIn("secret", json.dumps(state))

    def test_site_caps_default_and_validate_overrides(self):
        root = Path(__file__).resolve().parents[2]
        data = json.loads((root / "docs" / "pr-bot-site.example.json").read_text())
        cleaned = common.validate_site(data)
        for entry in cleaned["repositories"]:
            self.assertEqual(entry["max_open_prs"], common.OPEN_PR_CAP_PER_REPO)
            self.assertEqual(
                entry["max_open_prs_per_role"], common.OPEN_PR_CAP_PER_ROLE
            )
        overridden = json.loads(json.dumps(data))
        overridden["repositories"][0]["max_open_prs"] = 5
        overridden["repositories"][0]["max_open_prs_per_role"] = 1
        cleaned = common.validate_site(overridden)
        self.assertEqual(cleaned["repositories"][0]["max_open_prs"], 5)
        self.assertEqual(cleaned["repositories"][0]["max_open_prs_per_role"], 1)
        for key in ("max_open_prs", "max_open_prs_per_role"):
            for bad in (True, False, "3", 3.0, None, 0, 21, -1):
                bad_data = json.loads(json.dumps(data))
                bad_data["repositories"][0][key] = bad
                with self.assertRaises(common.BotRefusal):
                    common.validate_site(bad_data)
        for good in (1, 20):
            good_data = json.loads(json.dumps(data))
            good_data["repositories"][0]["max_open_prs"] = good
            good_data["repositories"][0]["max_open_prs_per_role"] = good
            common.validate_site(good_data)

    def test_require_outside_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            inside = root / "docs" / "site.json"
            outside = Path(tmp) / "site.json"
            with self.assertRaises(common.BotRefusal):
                common.require_outside_repo(inside, root, "site file")
            self.assertEqual(
                common.require_outside_repo(outside, root, "site file"), outside.resolve()
            )

    def test_state_roundtrip_rotation_and_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state = common.load_state(path)
            self.assertIsNone(state["last_failure"])
            site = {
                "repositories": [
                    {"repo": "podverse/a"},
                    {"repo": "podverse/b"},
                ]
            }
            entry, slice_index = common.select_repo_slice(site, state)
            self.assertEqual(entry["repo"], "podverse/a")
            self.assertEqual(slice_index, 0)
            common.advance_rotation(site, state, 3)
            self.assertEqual(state["rotation"], {"repo_index": 0, "slice": 1})
            common.advance_rotation(site, state, 3)
            common.advance_rotation(site, state, 3)
            self.assertEqual(state["rotation"], {"repo_index": 1, "slice": 0})
            common.mark_fingerprint(
                state,
                "podverse/bots",
                "docs-sync",
                "fp-1",
                now=1000,
                issue=4,
                url="https://github.com/podverse/bots/issues/4",
            )
            self.assertTrue(
                common.fingerprint_cooling(
                    state, "podverse/bots", "docs-sync", "fp-1", now=1000 + 10
                )
            )
            self.assertFalse(
                common.fingerprint_cooling(
                    state,
                    "podverse/bots",
                    "docs-sync",
                    "fp-1",
                    now=1000 + common.COOLDOWN_SECONDS + 1,
                )
            )
            common.record_failure(
                state, "podverse/bots", "docs-sync", "verification", 1, 2, now=50
            )
            common.record_skip(state, "podverse/bots", "docs-sync", "repo-cap", now=60)
            self.assertEqual(state["last_skip"]["reason"], "repo-cap")
            self.assertEqual(state["last_failure"]["exit_code"], 2)
            common.advance_rotation_repo(site, state)
            self.assertEqual(state["rotation"], {"repo_index": 0, "slice": 0})
            common.save_state(path, state)
            loaded = common.load_state(path)
            self.assertEqual(loaded["fingerprints"]["podverse/bots|docs-sync|fp-1"]["issue"], 4)
            self.assertEqual(loaded["last_failure"]["exit_code"], 2)
            self.assertEqual(
                loaded["last_skip"],
                {
                    "at": 60,
                    "repo": "podverse/bots",
                    "role": "docs-sync",
                    "reason": "repo-cap",
                },
            )

    def test_state_normalizes_legacy_and_last_skip(self):
        legacy = common._normalize_state(
            {
                "version": 1,
                "rotation": {"repo_index": 1, "slice": 2},
                "fingerprints": {},
                "last_failure": None,
            }
        )
        self.assertIsNone(legacy["last_skip"])
        normalized = common._normalize_state(
            {
                "last_skip": {
                    "at": 12,
                    "repo": "podverse/bots",
                    "role": "code-cleaner",
                    "reason": "branch-exists",
                }
            }
        )
        self.assertEqual(
            normalized["last_skip"],
            {
                "at": 12,
                "repo": "podverse/bots",
                "role": "code-cleaner",
                "reason": "branch-exists",
            },
        )
        for bad in ("text", {"at": True}, {"reason": 5}):
            with self.assertRaises(common.BotRefusal):
                common._normalize_state({"last_skip": bad})

    def test_advance_rotation_repo_wraps_and_resets_slice(self):
        state = common.default_state()
        state["rotation"] = {"repo_index": 1, "slice": 3}
        site = {
            "repositories": [
                {"repo": "podverse/a"},
                {"repo": "podverse/b"},
            ]
        }
        common.advance_rotation_repo(site, state)
        self.assertEqual(state["rotation"], {"repo_index": 0, "slice": 0})

    def test_load_state_rejects_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text("not json", encoding="utf-8")
            with self.assertRaises(common.BotRefusal):
                common.load_state(path)


class GuardrailAndRedactionTest(unittest.TestCase):
    def test_path_guardrails(self):
        self.assertFalse(common.path_allowed(".env", "code-cleaner"))
        self.assertFalse(common.path_allowed("apps/web/.env.local", "code-cleaner"))
        self.assertFalse(common.path_allowed("secrets/app.json", "code-cleaner"))
        self.assertFalse(common.path_allowed("db/migrations/001.sql", "code-cleaner"))
        self.assertFalse(common.path_allowed("package-lock.json", "code-cleaner"))
        self.assertTrue(common.path_allowed("package-lock.json", "dep-hygiene"))
        self.assertTrue(common.path_allowed(".env.example", "docs-sync"))
        self.assertFalse(common.path_allowed(".env.example", "code-cleaner"))
        self.assertFalse(common.path_allowed(".env", "docs-sync"))
        self.assertTrue(common.path_allowed("apps/web/src/file.ts", "code-cleaner"))
        self.assertFalse(common.path_allowed("../escape.ts", "code-cleaner"))
        self.assertFalse(
            common.path_allowed("README.md", "docs-sync", extra_denylist=("*.md",))
        )
        with self.assertRaises(common.BotRefusal):
            common.validate_changed_paths(["src/a.py", ".env"], "code-cleaner")
        with self.assertRaises(common.BotRefusal):
            common.validate_changed_paths([], "code-cleaner")

    def test_redaction_refuses_without_echoing_value(self):
        secret = "ghp_" + "A" * 30
        self.assertEqual(common.find_redaction_match("ok " + secret), "github-token")
        with self.assertRaises(common.RedactionError) as caught:
            common.assert_public_text("token " + secret, "PR body")
        self.assertNotIn(secret, str(caught.exception))
        for value in (
            "dev@example.com",
            "100.64.12.4",
            "abc.tail1234.ts.net",
            "ntfy" + ".sh/topic",
        ):
            with self.assertRaises(common.RedactionError):
                common.assert_public_text(value)

    def test_redaction_accepts_normal_text(self):
        common.assert_public_text("The parser now checks empty input.")

    def test_gitleaks_failure_is_fail_closed(self):
        calls = []

        class Done(object):
            returncode = 1

        def fake_run(args, **kwargs):
            calls.append(args)
            return Done()

        with mock.patch.object(common.shutil, "which", return_value="/usr/bin/gitleaks"):
            with self.assertRaises(common.RedactionError):
                common.assert_public_text("normal text", "PR body", gitleaks=True, runner=fake_run)
        self.assertEqual(len(calls), 1)
        self.assertIn("--redact", calls[0])


class GitHubPublishHelpersTest(unittest.TestCase):
    TOKEN = "ghs_" + "a" * 30

    def test_token_validation_refuses_personal_tokens(self):
        self.assertEqual(common.assert_installation_token(self.TOKEN), self.TOKEN)
        with self.assertRaises(common.BotRefusal):
            common.assert_installation_token("ghp_" + "a" * 30)
        with self.assertRaises(common.BotRefusal):
            common.assert_installation_token("github_pat_" + "a" * 30)
        with self.assertRaises(common.BotRefusal):
            common.assert_installation_token("short")

    def test_pr_bot_labels_validate_role(self):
        self.assertEqual(
            common.pr_bot_labels("code-cleaner"),
            ["pr-bot", "pr-bot:code-cleaner"],
        )
        with self.assertRaises(common.BotRefusal):
            common.pr_bot_labels("unknown")

    def test_open_pr_count_matches_labels_or_branch_prefix_and_ignores_others(self):
        pulls = [
            {"number": 1, "head": {"ref": "bot/code-cleaner/one"}},
            {"number": 2, "head": {"ref": "operator/two"}, "labels": [{"name": "pr-bot:code-cleaner"}]},
            {
                "number": 3,
                "head": {"ref": "bot/code-cleaner/three"},
                "labels": [{"name": "pr-bot:code-cleaner"}],
            },
            {"number": 4, "head": {"ref": "bot/docs-sync/three"}, "labels": [{"name": "pr-bot"}]},
            {"number": 5, "head": {"ref": "feature/not-a-bot"}, "labels": [{"name": "other"}]},
            {"number": 6, "head": {"ref": "bot/unknown-role/x"}, "labels": []},
        ]
        with mock.patch.object(common, "github_request", return_value=pulls) as request:
            self.assertEqual(
                common.open_bot_pr_count("podverse/bots", "code-cleaner", self.TOKEN), 3
            )
            self.assertEqual(request.call_args[0][1], "/repos/podverse/bots/pulls?state=open&per_page=100&page=1")
        # PR 3 matches both label and branch but is counted once.
        with mock.patch.object(common, "github_request", return_value=pulls):
            result = common.check_pr_caps(
                "podverse/bots",
                "code-cleaner",
                self.TOKEN,
                repo_cap=10,
                role_cap=10,
            )
        self.assertEqual(result, {"ok": True, "reason": "", "repo_open": 3, "role_open": 3})

    def test_open_bot_pr_records_paginate(self):
        first = [
            {"number": index, "head": {"ref": "operator/" + str(index)}, "labels": []}
            for index in range(1, 101)
        ]
        second = [
            {"number": 101, "head": {"ref": "bot/docs-sync/page-two"}, "labels": []}
        ]
        paths = []

        def fake_request(method, path, **kwargs):
            paths.append(path)
            return first if path.endswith("page=1") else second

        with mock.patch.object(common, "github_request", side_effect=fake_request):
            result = common.check_pr_caps(
                "podverse/bots", "docs-sync", self.TOKEN, repo_cap=5, role_cap=5
            )
        self.assertEqual(len(paths), 2)
        self.assertTrue(paths[1].endswith("page=2"))
        self.assertEqual(result["repo_open"], 1)
        self.assertEqual(result["role_open"], 1)

    def test_check_pr_caps_reports_repo_and_role_caps(self):
        pulls = [
            {"number": 1, "head": {"ref": "bot/code-cleaner/one"}, "labels": [{"name": "pr-bot"}]},
            {"number": 2, "head": {"ref": "bot/code-cleaner/two"}, "labels": [{"name": "pr-bot"}]},
            {"number": 3, "head": {"ref": "bot/docs-sync/three"}, "labels": [{"name": "pr-bot"}]},
            {"number": 4, "head": {"ref": "operator/four"}, "labels": []},
        ]
        with mock.patch.object(common, "github_request", return_value=pulls):
            repo_hit = common.check_pr_caps(
                "podverse/bots", "code-cleaner", self.TOKEN
            )
            self.assertFalse(repo_hit["ok"])
            self.assertEqual(repo_hit["reason"], "repo-cap")
            self.assertEqual(repo_hit["repo_open"], 3)
            self.assertEqual(repo_hit["role_open"], 2)
            role_hit = common.check_pr_caps(
                "podverse/bots",
                "code-cleaner",
                self.TOKEN,
                repo_cap=5,
                role_cap=2,
            )
            self.assertFalse(role_hit["ok"])
            self.assertEqual(role_hit["reason"], "role-cap")
            ok = common.check_pr_caps(
                "podverse/bots",
                "code-cleaner",
                self.TOKEN,
                repo_cap=4,
                role_cap=3,
            )
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["reason"], "")
        with mock.patch.object(common, "github_request", return_value=pulls[:2]):
            self.assertEqual(
                common.ensure_pr_cap("podverse/bots", "code-cleaner", self.TOKEN, cap=3),
                2,
            )
            with self.assertRaises(common.BotRefusal):
                common.ensure_pr_cap(
                    "podverse/bots", "code-cleaner", self.TOKEN, cap=2, repo_cap=10
                )

    def test_branch_protection_requires_rules_approval_and_no_bypass(self):
        base_rules = [
            {"type": "deletion", "ruleset_id": 10},
            {"type": "non_fast_forward", "ruleset_id": 10},
            {
                "type": "pull_request",
                "ruleset_id": 10,
                "parameters": {"required_approving_review_count": 1},
            },
        ]

        def fake_request(method, path, **kwargs):
            if path == "/repos/podverse/bots/rules/branches/main":
                return base_rules
            if path == "/repos/podverse/bots/rulesets/10":
                return {"current_user_can_bypass": "never"}
            raise AssertionError(path)

        with mock.patch.object(common, "github_request", fake_request):
            self.assertTrue(
                common.assert_branch_protection("podverse/bots", "main", self.TOKEN)
            )

        with mock.patch.object(
            common,
            "github_request",
            side_effect=lambda method, path, **kwargs: base_rules[:-1]
            if path.endswith("/rules/branches/main")
            else {"current_user_can_bypass": "never"},
        ):
            with self.assertRaises(common.BotRefusal):
                common.assert_branch_protection("podverse/bots", "main", self.TOKEN)

        no_review = list(base_rules)
        no_review[-1] = {
            "type": "pull_request",
            "ruleset_id": 10,
            "parameters": {"required_approving_review_count": 0},
        }
        with mock.patch.object(
            common,
            "github_request",
            side_effect=lambda method, path, **kwargs: no_review
            if path.endswith("/rules/branches/main")
            else {"current_user_can_bypass": "never"},
        ):
            with self.assertRaises(common.BotRefusal):
                common.assert_branch_protection("podverse/bots", "main", self.TOKEN)

        with mock.patch.object(
            common,
            "github_request",
            side_effect=lambda method, path, **kwargs: base_rules
            if path.endswith("/rules/branches/main")
            else {"current_user_can_bypass": "always"},
        ):
            with self.assertRaises(common.BotRefusal):
                common.assert_branch_protection("podverse/bots", "main", self.TOKEN)

    def test_bot_branch_validation(self):
        self.assertEqual(
            common.validate_bot_branch("bot/dep-hygiene/fix-lock", role="dep-hygiene"),
            ("dep-hygiene", "fix-lock"),
        )
        for bad in ("main", "feature/x", "bot/code-cleaner/UPPER", "bot/unknown/x"):
            with self.assertRaises(common.BotRefusal):
                common.validate_bot_branch(bad)

    def test_mint_app_jwt_and_installation_token(self):
        captured = {}
        token = common.mint_installation_token(
            "app-jwt",
            "42",
            request=lambda method, path, **kwargs: captured.update(
                {"method": method, "path": path, **kwargs}
            )
            or {"token": self.TOKEN},
        )
        self.assertEqual(token, self.TOKEN)
        self.assertEqual(captured["path"], "/app/installations/42/access_tokens")
        jwt = common.mint_app_jwt(
            "123",
            "-----BEGIN RSA PRIVATE KEY-----\nfake\n-----END RSA PRIVATE KEY-----",
            now=1000,
            signer=lambda pem, data: b"signature",
        )
        parts = jwt.split(".")
        self.assertEqual(len(parts), 3)
        payload = json.loads(
            base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)).decode()
        )
        self.assertEqual(payload["iss"], "123")
        self.assertEqual(payload["iat"], 940)
        self.assertEqual(payload["exp"], 1540)
        with self.assertRaises(common.BotRefusal):
            common.mint_installation_token(
                "jwt", "42", request=lambda *a, **k: {"token": "ghp_" + "a" * 30}
            )

    def test_openssl_signer_keeps_binary_signature_bytes(self):
        done = mock.Mock(returncode=0, stdout=b"\xed\x01\x02\x03")
        with mock.patch.object(common.shutil, "which", return_value="/usr/bin/openssl"), mock.patch.object(
            common.subprocess, "run", return_value=done
        ) as run:
            signature = common._openssl_sign_rs256(
                "-----BEGIN RSA PRIVATE KEY-----\nfake\n-----END RSA PRIVATE KEY-----",
                b"signing-input",
            )
        self.assertEqual(signature, b"\xed\x01\x02\x03")
        self.assertIsInstance(run.call_args.kwargs["input"], bytes)
        self.assertFalse(run.call_args.kwargs.get("text", False))

    def test_credentials_from_env_and_openbao(self):
        key = "-----BEGIN RSA PRIVATE KEY-----\nfake\n-----END RSA PRIVATE KEY-----"
        env = {
            "PODVERSE_PR_BOT_APP_ID": "123",
            "PODVERSE_PR_BOT_INSTALLATION_ID": "456",
            "PODVERSE_PR_BOT_APP_PRIVATE_KEY": key,
        }
        creds = common.load_app_credentials("podverse", env=env)
        self.assertEqual((creds.app_id, creds.installation_id), ("123", "456"))
        creds = common.load_app_credentials("metaboost", env=env)
        self.assertEqual((creds.app_id, creds.installation_id), ("123", "456"))

        seen = []

        def reader(path, name):
            seen.append((path, name))
            if name.endswith("_env"):
                return "PR_BOT_APP_ID=77\nPR_BOT_INSTALLATION_ID=88\n"
            return key

        creds = common.load_app_credentials(
            "metaboost", env={}, openbao_reader=reader
        )
        self.assertEqual((creds.app_id, creds.installation_id), ("77", "88"))
        self.assertEqual(
            seen,
            [
                ("secret/bots/runner", "podverse-pr-bot_env"),
                ("secret/bots/runner", "podverse-pr-bot_github_app_pem"),
            ],
        )
        with self.assertRaises(common.BotRefusal):
            common.load_app_credentials("podverse", env={}, openbao_reader=lambda p, k: "")

    def test_git_auth_env_keeps_token_out_of_argv(self):
        env = common.git_auth_env(self.TOKEN, base_env={})
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "http.extraHeader")
        expected = base64.b64encode(
            ("x-access-token:" + self.TOKEN).encode("ascii")
        ).decode("ascii")
        self.assertEqual(env["GIT_CONFIG_VALUE_0"], "Authorization: Basic " + expected)


if __name__ == "__main__":
    unittest.main()
