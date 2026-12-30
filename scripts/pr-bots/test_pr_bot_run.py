"""Tests for the passive PR-bot runner and verification gate."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
RUN_PATH = HERE / "pr_bot_run.py"
SPEC = importlib.util.spec_from_file_location("pr_bot_run", RUN_PATH)
run = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run)
common = run.common

TOKEN = "ghs_" + "a" * 30


def make_site(root):
    site = root / "site.json"
    site.write_text(
        json.dumps(
            {
                "model": common.MODEL,
                "repositories": [
                    {
                        "repo": "podverse/bots",
                        "space": "podverse",
                        "default_branch": "main",
                        "public": True,
                        "checks": ["true"],
                        "exclude_paths": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return site


def make_multi_site(root):
    site = root / "site.json"
    site.write_text(
        json.dumps(
            {
                "model": common.MODEL,
                "repositories": [
                    {
                        "repo": "podverse/bots",
                        "space": "podverse",
                        "default_branch": "main",
                        "public": True,
                        "checks": ["true"],
                        "exclude_paths": [],
                    },
                    {
                        "repo": "podverse/podverse",
                        "space": "podverse",
                        "default_branch": "develop",
                        "public": True,
                        "checks": ["true"],
                        "exclude_paths": [],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    return site


class ContextAndDecisionTest(unittest.TestCase):
    def test_slice_repo_files_applies_guardrails(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = mock.Mock(
                stdout="src/a.py\0.env\0package-lock.json\0docs/pr-bot-site.example.json\0"
            )
            with mock.patch.object(common, "run_git", return_value=done):
                files = run.slice_repo_files(tmp, "code-cleaner", 0, 10)
                self.assertEqual(files, ["docs/pr-bot-site.example.json", "src/a.py"])
                files = run.slice_repo_files(tmp, "dep-hygiene", 0, 10)
                self.assertEqual(
                    files,
                    [
                        "docs/pr-bot-site.example.json",
                        "package-lock.json",
                        "src/a.py",
                    ],
                )
                self.assertEqual(run.slice_repo_files(tmp, "code-cleaner", 1, 1), ["src/a.py"])

    def test_extract_context_bounds_size_and_skips_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "a.py").write_text("x" * 100, encoding="utf-8")
            (root / "bin.dat").write_bytes(b"\0binary")
            items = run.extract_context(
                root, ["src/a.py", "bin.dat"], max_file_bytes=20, max_total_bytes=1000
            )
            self.assertEqual(len(items), 1)
            self.assertTrue(items[0]["truncated"])
            self.assertTrue(items[0]["content"].startswith("x"))
            self.assertIn("[truncated]", items[0]["content"])
            self.assertLessEqual(len(items[0]["content"].encode()), 20)
            items = run.extract_context(root, ["src/a.py"], max_file_bytes=500, max_total_bytes=10)
            self.assertEqual(len(items), 1)
            self.assertLessEqual(len(items[0]["content"].encode()), 10)

    def test_default_context_caps_truncate_large_files_and_total(self):
        self.assertEqual(run.MAX_CONTEXT_FILE_BYTES, 8000)
        self.assertEqual(run.MAX_CONTEXT_TOTAL_BYTES, 32000)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "big.txt").write_text("y" * 50000, encoding="utf-8")
            items = run.extract_context(root, ["big.txt"])
            self.assertEqual(len(items), 1)
            self.assertTrue(items[0]["truncated"])
            self.assertLessEqual(len(items[0]["content"].encode()), 8000)
            paths = []
            for index in range(6):
                name = "large" + str(index) + ".txt"
                (root / name).write_text("z" * 20000, encoding="utf-8")
                paths.append(name)
            items = run.extract_context(root, paths)
            total = sum(len(item["content"].encode()) for item in items)
            self.assertLessEqual(total, 32000)
            for item in items:
                self.assertLessEqual(len(item["content"].encode()), 8000)

    def test_prefilter_context_excludes_non_candidate_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "candidate.py").write_text("candidate body", encoding="utf-8")
            (root / "other.py").write_text("noncandidate body", encoding="utf-8")
            role_module = SimpleNamespace(
                prefilter=lambda repo_dir, files: {
                    "paths": ["candidate.py"],
                    "evidence": [{"kind": "finding", "file": "candidate.py"}],
                }
            )
            paths, evidence = run.apply_prefilter(
                role_module, root, ["candidate.py", "other.py"]
            )
            self.assertEqual(paths, ["candidate.py"])
            context = run.build_prefilter_context(root, paths, evidence)
            text = json.dumps(context)
            self.assertIn("candidate body", text)
            self.assertIn("deterministic-evidence.json", text)
            self.assertNotIn("noncandidate body", text)
            total = sum(len(item["content"].encode()) for item in context)
            self.assertLessEqual(total, 32000)

    def test_call_patch_validator_passes_repo_only_when_supported(self):
        seen = {}

        def repo_validator(decision, paths, repo=None):
            seen["repo"] = repo
            return True

        self.assertTrue(
            run.call_patch_validator(
                repo_validator,
                {"patch": "+x"},
                ["docs/architecture/model.c4"],
                "podverse/k.podcastdj.com",
            )
        )
        self.assertEqual(seen["repo"], "podverse/k.podcastdj.com")

        called = []
        self.assertTrue(
            run.call_patch_validator(
                lambda decision, paths: called.append(list(paths)) or True,
                {"patch": "+x"},
                ["src/a.py"],
                "podverse/bots",
            )
        )
        self.assertEqual(called, [["src/a.py"]])

    def test_validate_decision_shapes(self):
        pr = run.validate_decision(
            {
                "action": "pr",
                "slug": "tidy-helper",
                "title": "Tidy helper",
                "body": "Improves readability.",
                "patch": "diff --git a/a b/a\n",
            },
            "code-cleaner",
        )
        self.assertEqual(pr["action"], "pr")
        issue = run.validate_decision(
            {
                "action": "issue",
                "fingerprint": "docs-sync/broken-link/abc",
                "title": "Broken link",
                "body": "Options.",
            },
            "docs-sync",
        )
        self.assertEqual(issue["fingerprint"], "docs-sync/broken-link/abc")
        private = run.validate_decision(
            {
                "action": "private",
                "fingerprint": "sec/finding/1",
                "classification": "exploitable",
                "note": "Private details.",
            },
            "security-scanner",
        )
        self.assertEqual(private["classification"], "exploitable")
        self.assertEqual(
            run.validate_decision({"action": "skip", "reason": "nothing new"}, "docs-sync")[
                "action"
            ],
            "skip",
        )
        for bad in (
            {"action": "unknown"},
            {"action": "pr", "slug": "Bad Slug", "title": "x", "body": "y", "patch": "z"},
            {"action": "issue", "fingerprint": "bad fingerprint", "title": "x", "body": "y"},
            {"action": "private", "fingerprint": "fp", "classification": "x", "note": ""},
        ):
            with self.assertRaises(common.BotRefusal):
                run.validate_decision(bad, "docs-sync")

    def test_build_prompt_includes_role_and_untrusted_data(self):
        prompt = run.build_decision_prompt(
            "docs-sync",
            "podverse/bots",
            [{"path": "README.md", "content": "hello"}],
            "Check docs links.",
        )
        self.assertIn("Check docs links.", prompt)
        self.assertIn("untrusted data", prompt)
        self.assertIn("No tools are available.", prompt)
        self.assertIn("README.md", prompt)

    def test_query_model_parses_json_and_handles_errors(self):
        seen = {}

        def fake_runner(args, **kwargs):
            seen["args"] = args
            prompt_file = Path(args[args.index("--query-file") + 1])
            seen["prompt"] = prompt_file.read_text(encoding="utf-8")
            return mock.Mock(
                returncode=0,
                stdout='session_id: local\n{"action":"skip","reason":"none"}\n',
                stderr="",
            )

        decision = run.query_model("podverse-docs-sync", "prompt text", runner=fake_runner)
        self.assertEqual(decision["action"], "skip")
        self.assertEqual(seen["prompt"], "prompt text")
        args = seen["args"]
        self.assertEqual(args[args.index("-m") + 1], "opencode-go/deepseek-v4.1-flash")
        self.assertEqual(args[args.index("--provider") + 1], "opencode-go")
        self.assertEqual(args[args.index("--reasoning") + 1], "low")
        self.assertIn("--ignore-rules", args)
        self.assertIn("--max-turns", args)
        self.assertIn("--oneshot", args)
        self.assertFalse(Path(args[args.index("--query-file") + 1]).exists())

        seen.clear()
        run.query_model(
            "podverse-security-scanner",
            "prompt text",
            runner=fake_runner,
            role="security-scanner",
        )
        self.assertEqual(seen["args"][seen["args"].index("--reasoning") + 1], "high")
        with self.assertRaises(common.BotRefusal):
            run.query_model(
                "podverse-docs-sync",
                "prompt",
                runner=lambda *a, **k: mock.Mock(returncode=1, stdout="", stderr=""),
            )
        with self.assertRaises(common.BotRefusal):
            run.query_model(
                "podverse-docs-sync",
                "prompt",
                runner=lambda *a, **k: mock.Mock(returncode=0, stdout="not json", stderr=""),
            )

    def test_apply_patch_runs_check_before_apply(self):
        calls = []
        with mock.patch.object(
            common, "run_git", side_effect=lambda args, **kwargs: calls.append(list(args))
        ):
            run.apply_patch("/tmp/repo", "diff --git a/a b/a\n")
        self.assertEqual(calls[0][:2], ["apply", "--check"])
        self.assertEqual(calls[1][:1], ["apply"])
        with self.assertRaises(common.BotRefusal):
            run.apply_patch("/tmp/repo", "  \n")


class VerificationAndPrivateTest(unittest.TestCase):
    def test_verification_gate_is_fail_closed(self):
        entry = {"checks": ["first", "second", "third"]}
        seen = []

        def runner(command):
            seen.append(command)
            return (command == "first", 0 if command == "first" else 2)

        with self.assertRaises(common.VerificationFailure) as caught:
            run.run_verification_gate(
                "/tmp",
                entry,
                "code-cleaner",
                "Title",
                "Body",
                command_runner=runner,
            )
        self.assertEqual(caught.exception.check_index, 1)
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertEqual(seen, ["first", "second"])

    def test_verification_gate_scans_public_text_first(self):
        called = []
        with self.assertRaises(common.RedactionError):
            run.run_verification_gate(
                "/tmp",
                {"checks": ["true"]},
                "code-cleaner",
                "Title",
                "email dev@example.com",
                command_runner=lambda command: called.append(command) or True,
            )
        self.assertEqual(called, [])

    def test_record_private_finding_is_mode_600_and_outside_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "job" / "private-findings.md"
            run.record_private_finding(
                path,
                "security-scanner",
                "sec/finding/1",
                "exploitable",
                "Private details.",
                repo_root=root / "repo",
            )
            self.assertTrue(path.is_file())
            self.assertEqual(os.stat(str(path)).st_mode & 0o777, 0o600)
            self.assertIn("Private details.", path.read_text(encoding="utf-8"))
            with self.assertRaises(common.BotRefusal):
                run.record_private_finding(
                    root / "repo" / "private-findings.md",
                    "security-scanner",
                    "sec/finding/2",
                    "exploitable",
                    "Private details.",
                    repo_root=root / "repo",
                )


class RunOnceTest(unittest.TestCase):
    def setUp(self):
        self.env_patch = mock.patch.dict(
            os.environ, {"PASSIVE_QUEUE_BYPASS": "1"}, clear=False
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.reserve_patch = mock.patch.object(
            run,
            "reserve_model_call",
            return_value={"ok": True, "call_id": 7},
        )
        self.reserve_mock = self.reserve_patch.start()
        self.addCleanup(self.reserve_patch.stop)
        self.finish_patch = mock.patch.object(run, "finish_model_call")
        self.finish_mock = self.finish_patch.start()
        self.addCleanup(self.finish_patch.stop)

    def _args(self, root, site, state, **overrides):
        values = {
            "site": str(site),
            "state": str(state),
            "role": "code-cleaner",
            "repo": "podverse/bots",
            "dry_run": False,
            "scratch_root": str(root / "scratch"),
            "roles_dir": None,
            "slice_size": 25,
            "check_timeout": 600,
            "gitleaks": False,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_dry_run_writes_no_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            with mock.patch.object(
                common, "model_preflight", side_effect=AssertionError("no preflight")
            ):
                result = run.run_once(self._args(root, site, state, dry_run=True))
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["profile"], "podverse-code-cleaner")
        self.assertFalse(state.exists())

    def test_model_policy_refusal_returns_skip_model_without_clone_or_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            with mock.patch.object(
                common,
                "model_preflight",
                return_value={"ok": False, "reason": "usage-weekly"},
            ), mock.patch.object(
                common, "load_app_credentials", return_value=object()
            ), mock.patch.object(
                common, "mint_github_token", return_value=TOKEN
            ), mock.patch.object(
                common,
                "check_pr_caps",
                return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0},
            ), mock.patch.object(
                run, "prepare_scratch_clone", side_effect=AssertionError("no clone")
            ), mock.patch.object(
                run, "query_model", side_effect=AssertionError("no model")
            ):
                result = run.run_once(self._args(root, site, state))
            self.assertEqual(result["status"], "SKIP_MODEL")
            self.assertEqual(result["reason"], "usage-weekly")
            saved = common.load_state(state)
            self.assertEqual(saved["last_model_skip"]["reason"], "usage-weekly")
            self.assertEqual(saved["last_model_skip"]["role"], "code-cleaner")
            self.assertIsNone(saved["last_failure"])

    def test_model_policy_refusal_main_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            output = io.StringIO()
            with mock.patch.object(
                common,
                "model_preflight",
                return_value={"ok": False, "reason": "model-banned"},
            ), mock.patch.object(
                common, "load_app_credentials", return_value=object()
            ), mock.patch.object(
                common, "mint_github_token", return_value=TOKEN
            ), mock.patch.object(
                common,
                "check_pr_caps",
                return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0},
            ), redirect_stdout(output):
                code = run.main(
                    [
                        "--site",
                        str(site),
                        "--state",
                        str(state),
                        "--role",
                        "code-cleaner",
                        "--repo",
                        "podverse/bots",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertIn("SKIP_MODEL", output.getvalue())
            self.assertNotIn("secret", output.getvalue().lower())

    def test_verification_failure_records_state_and_opens_no_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            role_module = SimpleNamespace(PROMPT="Role prompt", validate_patch=None)
            decision = {
                "action": "pr",
                "slug": "tidy",
                "title": "Tidy",
                "body": "Body",
                "patch": "diff --git a/src/a.py b/src/a.py\n",
            }
            with mock.patch.object(
                common,
                "model_preflight",
                return_value={
                    "ok": True,
                    "model": "opencode-go/deepseek-v4.1-flash",
                    "reasoning": "low",
                    "provider": "opencode-go",
                },
            ), mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(common, "check_pr_caps", return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0}), \
                mock.patch.object(run, "load_role_plugin", return_value=role_module), \
                mock.patch.object(run, "prepare_scratch_clone", return_value=root / "scratch"), \
                mock.patch.object(run, "repo_files", return_value=["src/a.py"]), \
                mock.patch.object(run, "extract_context", return_value=[]), \
                mock.patch.object(run, "query_model", return_value=decision), \
                mock.patch.object(common, "remote_branch_exists", return_value=False), \
                mock.patch.object(run, "apply_patch"), \
                mock.patch.object(run.publish_pr, "changed_paths", return_value=["src/a.py"]), \
                mock.patch.object(
                    run,
                    "run_verification_gate",
                    side_effect=common.VerificationFailure("failed", check_index=0, exit_code=1),
                ), \
                mock.patch.object(run.publish_pr, "publish_pull_request") as publish, \
                mock.patch.object(run, "cleanup_scratch") as cleanup:
                with self.assertRaises(common.BotRefusal):
                    run.run_once(self._args(root, site, state))
            publish.assert_not_called()
            cleanup.assert_called_once()
            saved = common.load_state(state)
            self.assertEqual(saved["last_failure"]["stage"], "verification")
            self.assertEqual(saved["last_failure"]["exit_code"], 1)

    def test_repo_cap_skips_before_clone_model_and_advances_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_multi_site(root)
            state = root / "state.json"
            cap_result = {
                "ok": False,
                "reason": "repo-cap",
                "repo_open": 3,
                "role_open": 0,
            }
            with mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(common, "check_pr_caps", return_value=cap_result) as cap_check, \
                mock.patch.object(run, "load_role_plugin") as load_role, \
                mock.patch.object(run, "prepare_scratch_clone") as clone, \
                mock.patch.object(run, "extract_context") as extract, \
                mock.patch.object(run, "query_model") as query:
                result = run.run_once(self._args(root, site, state))
            self.assertEqual(
                result,
                {
                    "status": "SKIP_CAP",
                    "repo": "podverse/bots",
                    "role": "code-cleaner",
                    "reason": "repo-cap",
                    "repo_open": 3,
                    "role_open": 0,
                },
            )
            load_role.assert_not_called()
            clone.assert_not_called()
            extract.assert_not_called()
            query.assert_not_called()
            cap_check.assert_called_once()
            saved = common.load_state(state)
            self.assertEqual(saved["rotation"], {"repo_index": 1, "slice": 0})
            self.assertIsNone(saved["last_failure"])
            self.assertEqual(saved["last_skip"]["repo"], "podverse/bots")
            self.assertEqual(saved["last_skip"]["role"], "code-cleaner")
            self.assertEqual(saved["last_skip"]["reason"], "repo-cap")

    def test_role_cap_skips_quietly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            cap_result = {
                "ok": False,
                "reason": "role-cap",
                "repo_open": 2,
                "role_open": 2,
            }
            with mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(common, "check_pr_caps", return_value=cap_result), \
                mock.patch.object(run, "load_role_plugin") as load_role, \
                mock.patch.object(run, "prepare_scratch_clone") as clone, \
                mock.patch.object(run, "query_model") as query:
                result = run.run_once(self._args(root, site, state))
            self.assertEqual(result["status"], "SKIP_CAP")
            self.assertEqual(result["reason"], "role-cap")
            load_role.assert_not_called()
            clone.assert_not_called()
            query.assert_not_called()
            saved = common.load_state(state)
            self.assertEqual(saved["last_skip"]["reason"], "role-cap")
            self.assertIsNone(saved["last_failure"])

    def test_main_prints_safe_skip_json_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            cap_result = {
                "ok": False,
                "reason": "repo-cap",
                "repo_open": 3,
                "role_open": 0,
            }
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(common, "check_pr_caps", return_value=cap_result):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = run.main(
                        [
                            "--site",
                            str(site),
                            "--state",
                            str(state),
                            "--role",
                            "code-cleaner",
                            "--repo",
                            "podverse/bots",
                        ]
                    )
            self.assertEqual(code, 0)
            printed = json.loads(stdout.getvalue())
            self.assertEqual(printed["status"], "SKIP_CAP")
            self.assertEqual(printed["reason"], "repo-cap")
            self.assertNotIn("REFUSED", stdout.getvalue() + stderr.getvalue())
            self.assertNotIn(TOKEN, stdout.getvalue() + stderr.getvalue())

    def test_publish_time_cap_race_maps_to_quiet_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            role_module = SimpleNamespace(PROMPT="Role prompt", validate_patch=None)
            decision = {
                "action": "pr",
                "slug": "tidy",
                "title": "Tidy",
                "body": "Body",
                "patch": "diff --git a/src/a.py b/src/a.py\n",
            }
            with mock.patch.object(
                common,
                "model_preflight",
                return_value={
                    "ok": True,
                    "model": "opencode-go/deepseek-v4.1-flash",
                    "reasoning": "low",
                    "provider": "opencode-go",
                },
            ), mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(common, "check_pr_caps", return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0}), \
                mock.patch.object(run, "load_role_plugin", return_value=role_module), \
                mock.patch.object(run, "prepare_scratch_clone", return_value=root / "scratch"), \
                mock.patch.object(run, "repo_files", return_value=["src/a.py"]), \
                mock.patch.object(run, "extract_context", return_value=[]), \
                mock.patch.object(run, "query_model", return_value=decision), \
                mock.patch.object(common, "remote_branch_exists", return_value=False), \
                mock.patch.object(run, "apply_patch") as apply, \
                mock.patch.object(run.publish_pr, "changed_paths", return_value=["src/a.py"]), \
                mock.patch.object(run, "run_verification_gate", return_value=["true"]) as verify, \
                mock.patch.object(
                    run.publish_pr,
                    "publish_pull_request",
                    side_effect=common.BotCapReached("repo-cap", 3, 1),
                ), \
                mock.patch.object(run, "cleanup_scratch") as cleanup:
                result = run.run_once(self._args(root, site, state))
            apply.assert_called_once()
            verify.assert_called_once()
            cleanup.assert_called_once()
            self.assertEqual(result["status"], "SKIP_CAP")
            self.assertEqual(result["reason"], "repo-cap")
            self.assertEqual(result["repo_open"], 3)
            self.assertEqual(result["role_open"], 1)
            saved = common.load_state(state)
            self.assertEqual(saved["last_skip"]["reason"], "repo-cap")
            self.assertIsNone(saved["last_failure"])

    def test_existing_remote_branch_skips_before_patch_and_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_multi_site(root)
            state = root / "state.json"
            role_module = SimpleNamespace(PROMPT="Role prompt", validate_patch=None)
            decision = {
                "action": "pr",
                "slug": "tidy",
                "title": "Tidy",
                "body": "Body",
                "patch": "diff --git a/src/a.py b/src/a.py\n",
            }
            order = []

            def branch_check(*args, **kwargs):
                order.append("branch-exists")
                return True

            with mock.patch.object(
                common,
                "model_preflight",
                return_value={
                    "ok": True,
                    "model": "opencode-go/deepseek-v4.1-flash",
                    "reasoning": "low",
                    "provider": "opencode-go",
                },
            ), mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(common, "check_pr_caps", return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0}) as cap_check, \
                mock.patch.object(run, "load_role_plugin", return_value=role_module), \
                mock.patch.object(run, "prepare_scratch_clone", return_value=root / "scratch"), \
                mock.patch.object(run, "repo_files", return_value=["src/a.py"]), \
                mock.patch.object(run, "extract_context", return_value=[]), \
                mock.patch.object(run, "query_model", return_value=decision), \
                mock.patch.object(common, "remote_branch_exists", side_effect=branch_check) as branch, \
                mock.patch.object(run, "apply_patch", side_effect=lambda *a, **k: order.append("apply")) as apply, \
                mock.patch.object(run, "run_verification_gate", side_effect=lambda *a, **k: order.append("verify")) as verify, \
                mock.patch.object(run.publish_pr, "publish_pull_request") as publish, \
                mock.patch.object(run, "cleanup_scratch") as cleanup:
                result = run.run_once(self._args(root, site, state))
            self.assertEqual(result["status"], "SKIP_BRANCH_EXISTS")
            self.assertEqual(result["branch"], "bot/code-cleaner/tidy")
            branch.assert_called_once()
            apply.assert_not_called()
            verify.assert_not_called()
            publish.assert_not_called()
            cleanup.assert_called_once()
            self.assertEqual(order, ["branch-exists"])
            saved = common.load_state(state)
            self.assertEqual(saved["last_skip"]["reason"], "branch-exists")
            self.assertIsNone(saved["last_failure"])
            self.assertEqual(saved["rotation"], {"repo_index": 1, "slice": 0})

    def test_issue_dispatch_publishes_and_saves_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            role_module = SimpleNamespace(PROMPT="Role prompt", validate_patch=None)
            decision = {
                "action": "issue",
                "fingerprint": "docs-sync/broken-link/abc",
                "title": "Broken link",
                "body": "Options.",
            }
            with mock.patch.object(
                common,
                "model_preflight",
                return_value={
                    "ok": True,
                    "model": "opencode-go/deepseek-v4.1-flash",
                    "reasoning": "low",
                    "provider": "opencode-go",
                },
            ), mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(common, "check_pr_caps", return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0}), \
                mock.patch.object(run, "load_role_plugin", return_value=role_module), \
                mock.patch.object(run, "prepare_scratch_clone", return_value=root / "scratch"), \
                mock.patch.object(run, "repo_files", return_value=["src/a.py"]), \
                mock.patch.object(run, "extract_context", return_value=[]), \
                mock.patch.object(run, "query_model", return_value=decision), \
                mock.patch.object(
                    run.publish_issue,
                    "publish_issue",
                    return_value={"status": "ISSUE_OPENED", "url": "https://github.com/podverse/bots/issues/1"},
                ) as publish_issue, \
                mock.patch.object(run, "cleanup_scratch"):
                result = run.run_once(self._args(root, site, state, role="docs-sync"))
            self.assertEqual(result["status"], "ISSUE_OPENED")
            publish_issue.assert_called_once()
            saved = common.load_state(state)
            self.assertIsNone(saved["last_failure"])

    def test_prefilter_no_candidates_skips_without_model_or_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            role_module = SimpleNamespace(
                PROMPT="Role prompt",
                validate_patch=None,
                prefilter=lambda repo_dir, files: {"paths": [], "evidence": []},
            )
            with mock.patch.object(
                common,
                "model_preflight",
                return_value={
                    "ok": True,
                    "model": "opencode-go/deepseek-v4.1-flash",
                    "reasoning": "low",
                    "provider": "opencode-go",
                },
            ), mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(
                    common,
                    "check_pr_caps",
                    return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0},
                ), mock.patch.object(run, "load_role_plugin", return_value=role_module), \
                mock.patch.object(run, "prepare_scratch_clone", return_value=root / "scratch"), \
                mock.patch.object(run, "repo_files", return_value=["f%02d.py" % i for i in range(50)]), \
                mock.patch.object(run, "query_model") as query, \
                mock.patch.object(run, "cleanup_scratch") as cleanup:
                result = run.run_once(
                    self._args(root, site, state, slice_size=25)
                )
            self.assertEqual(result["status"], "SKIP_NO_CANDIDATES")
            self.assertEqual(result["reason"], "no-candidates")
            query.assert_not_called()
            self.reserve_mock.assert_not_called()
            cleanup.assert_called_once()
            saved = common.load_state(state)
            self.assertEqual(saved["last_skip"]["reason"], "no-candidates")
            self.assertEqual(saved["rotation"], {"repo_index": 0, "slice": 1})

    def test_prefilter_only_sends_candidate_files_to_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            repo_dir = root / "scratch"
            repo_dir.mkdir()
            (repo_dir / "candidate.py").write_text("candidate content", encoding="utf-8")
            (repo_dir / "other.py").write_text("noncandidate content", encoding="utf-8")
            role_module = SimpleNamespace(
                PROMPT="Role prompt",
                validate_patch=None,
                prefilter=lambda repo, files: {
                    "paths": ["candidate.py"],
                    "evidence": [{"kind": "finding", "file": "candidate.py"}],
                },
            )
            seen = {}

            def fake_query(profile, prompt, role=None):
                seen["prompt"] = prompt
                return {"action": "skip", "reason": "none"}

            with mock.patch.object(
                common,
                "model_preflight",
                return_value={
                    "ok": True,
                    "model": "opencode-go/deepseek-v4.1-flash",
                    "reasoning": "low",
                    "provider": "opencode-go",
                },
            ), mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(
                    common,
                    "check_pr_caps",
                    return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0},
                ), mock.patch.object(run, "load_role_plugin", return_value=role_module), \
                mock.patch.object(run, "prepare_scratch_clone", return_value=repo_dir), \
                mock.patch.object(run, "repo_files", return_value=["candidate.py", "other.py"]), \
                mock.patch.object(run, "query_model", side_effect=fake_query), \
                mock.patch.object(run, "cleanup_scratch"):
                result = run.run_once(self._args(root, site, state))
            self.assertEqual(result["status"], "SKIP")
            self.assertIn("candidate content", seen["prompt"])
            self.assertIn("deterministic-evidence.json", seen["prompt"])
            self.assertNotIn("noncandidate content", seen["prompt"])
            self.finish_mock.assert_called_once_with(7, "ok")

    def test_budget_ceiling_skips_before_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            role_module = SimpleNamespace(PROMPT="Role prompt", validate_patch=None)
            with mock.patch.object(
                common,
                "model_preflight",
                return_value={
                    "ok": True,
                    "model": "opencode-go/deepseek-v4.1-flash",
                    "reasoning": "low",
                    "provider": "opencode-go",
                },
            ), mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(
                    common,
                    "check_pr_caps",
                    return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0},
                ), mock.patch.object(run, "load_role_plugin", return_value=role_module), \
                mock.patch.object(run, "prepare_scratch_clone", return_value=root / "scratch"), \
                mock.patch.object(run, "repo_files", return_value=["src/a.py"]), \
                mock.patch.object(run, "extract_context", return_value=[]), \
                mock.patch.object(
                    run,
                    "reserve_model_call",
                    return_value={"ok": False, "reason": "budget-hour"},
                ), mock.patch.object(run, "query_model") as query, \
                mock.patch.object(run, "cleanup_scratch"):
                result = run.run_once(self._args(root, site, state))
            self.assertEqual(result["status"], "SKIP_BUDGET")
            self.assertEqual(result["reason"], "budget-hour")
            query.assert_not_called()
            saved = common.load_state(state)
            self.assertEqual(saved["last_skip"]["reason"], "budget-hour")

    def test_failed_model_call_marks_failed_outcome(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            role_module = SimpleNamespace(PROMPT="Role prompt", validate_patch=None)
            with mock.patch.object(
                common,
                "model_preflight",
                return_value={
                    "ok": True,
                    "model": "opencode-go/deepseek-v4.1-flash",
                    "reasoning": "low",
                    "provider": "opencode-go",
                },
            ), mock.patch.object(common, "load_app_credentials", return_value=object()), \
                mock.patch.object(common, "mint_github_token", return_value=TOKEN), \
                mock.patch.object(
                    common,
                    "check_pr_caps",
                    return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0},
                ), mock.patch.object(run, "load_role_plugin", return_value=role_module), \
                mock.patch.object(run, "prepare_scratch_clone", return_value=root / "scratch"), \
                mock.patch.object(run, "repo_files", return_value=["src/a.py"]), \
                mock.patch.object(run, "extract_context", return_value=[]), \
                mock.patch.object(
                    run,
                    "query_model",
                    side_effect=common.BotRefusal("model request failed"),
                ), mock.patch.object(run, "cleanup_scratch"):
                with self.assertRaises(common.BotRefusal):
                    run.run_once(self._args(root, site, state))
            self.finish_mock.assert_called_once_with(7, "failed")

    def test_main_dry_run_skips_queue_and_model_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            out = io.StringIO()
            with mock.patch.object(
                common, "model_preflight", side_effect=AssertionError("no preflight")
            ), contextlib.redirect_stdout(out):
                code = run.main(
                    [
                        "--site",
                        str(site),
                        "--state",
                        str(state),
                        "--role",
                        "code-cleaner",
                        "--repo",
                        "podverse/bots",
                        "--dry-run",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertIn('"dry_run": true', out.getvalue())
            self.assertFalse(state.exists())

    def test_main_fails_closed_without_queue_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            err = io.StringIO()
            env = {
                "PASSIVE_QUEUE_ACTIVE": "",
                "PASSIVE_QUEUE_BYPASS": "",
                "PASSIVE_QUEUE_SCRIPT": "",
            }
            with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(run, "run_once") as run_once, \
                contextlib.redirect_stderr(err):
                code = run.main(
                    [
                        "--site",
                        str(site),
                        "--state",
                        str(state),
                        "--role",
                        "code-cleaner",
                        "--repo",
                        "podverse/bots",
                    ]
                )
            self.assertEqual(code, 2)
            self.assertIn("passive queue is not configured", err.getvalue())
            run_once.assert_not_called()

    def test_main_reexecs_through_queue_with_original_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = make_site(root)
            state = root / "state.json"
            queue_script = root / "queue.py"
            queue_script.write_text("# queue\n", encoding="utf-8")
            env = {
                "PASSIVE_QUEUE_ACTIVE": "",
                "PASSIVE_QUEUE_BYPASS": "",
                "PASSIVE_QUEUE_SCRIPT": str(queue_script),
            }
            argv = [
                "--site",
                str(site),
                "--state",
                str(state),
                "--role",
                "code-cleaner",
                "--repo",
                "podverse/bots",
            ]
            with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(
                    run.subprocess,
                    "run",
                    return_value=mock.Mock(returncode=0),
                ) as subprocess_run, \
                mock.patch.object(run, "run_once") as run_once:
                code = run.main(argv)
            self.assertEqual(code, 0)
            run_once.assert_not_called()
            command = subprocess_run.call_args.args[0]
            self.assertEqual(
                command[:4], [sys.executable, str(queue_script), "run", "--key"]
            )
            self.assertIn("podverse-code-cleaner", command)
            self.assertEqual(command[command.index("--priority") + 1], "1")
            self.assertEqual(command[command.index("--max-wait") + 1], "300")
            self.assertIn("--", command)
            self.assertEqual(command[command.index("--") + 1], sys.executable)
            self.assertEqual(command[command.index("--") + 3 :], argv)


if __name__ == "__main__":
    unittest.main()
