"""Tests for triage-digest ntfy retry and failure-notice behavior."""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).with_name("triage-digest.py")
SPEC = importlib.util.spec_from_file_location("triage_digest", SCRIPT)
digest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(digest)


class FakeResponse:
    def __init__(self, body=""):
        self.body = body.encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TriageDigestRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.old_cursor = digest.CURSOR
        self.old_failures = digest.FAILURES
        self.old_topic = digest.topic_url
        self.old_fetch = digest.fetch_messages
        digest.CURSOR = root / "ntfy-cursor.json"
        digest.FAILURES = root / "ntfy-read-failures.json"
        digest.topic_url = lambda: "https://example.invalid/topic"
        self.env_patch = mock.patch.dict(
            os.environ, {"PASSIVE_QUEUE_BYPASS": "1"}, clear=False
        )
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        digest.CURSOR = self.old_cursor
        digest.FAILURES = self.old_failures
        digest.topic_url = self.old_topic
        digest.fetch_messages = self.old_fetch
        self.tmp.cleanup()

    def test_transient_error_retries_with_backoff(self):
        sleeps = []
        calls = [urllib.error.URLError(OSError("first")), FakeResponse("")]

        def fake_urlopen(request, timeout):
            value = calls.pop(0)
            if isinstance(value, Exception):
                raise value
            return value

        with mock.patch.object(digest.urllib.request, "urlopen", fake_urlopen):
            self.assertEqual(digest.fetch_messages("https://example.invalid/t", "12h", sleeps.append), [])
        self.assertEqual(sleeps, [2])

    def test_http_404_does_not_retry(self):
        sleeps = []
        error = urllib.error.HTTPError("https://example.invalid/t", 404, "no", {}, io.BytesIO())
        with mock.patch.object(digest.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(urllib.error.HTTPError):
                digest.fetch_messages("https://example.invalid/t", "12h", sleeps.append)
        self.assertEqual(sleeps, [])

    def test_first_failure_silent_and_second_notifies_without_url(self):
        def fail(base, since):
            raise urllib.error.URLError(OSError("dns"))

        digest.fetch_messages = fail
        first_err = io.StringIO()
        with redirect_stderr(first_err):
            self.assertEqual(digest.main(), 0)
        self.assertEqual(first_err.getvalue(), "")
        self.assertFalse(digest.CURSOR.exists())
        self.assertEqual(json.loads(digest.FAILURES.read_text())["consecutive"], 1)

        second_err = io.StringIO()
        with redirect_stderr(second_err):
            self.assertEqual(digest.main(), 1)
        text = second_err.getvalue()
        self.assertIn("ntfy read failed after 3 attempts", text)
        self.assertNotIn("example.invalid", text)
        self.assertEqual(json.loads(digest.FAILURES.read_text())["consecutive"], 2)

        digest.fetch_messages = lambda base, since: []
        self.assertEqual(digest.main(), 0)
        self.assertFalse(digest.FAILURES.exists())


class TriagePriorityModelTest(unittest.TestCase):
    def test_priority_call_uses_guard_result_and_explicit_flags(self):
        seen = []
        guard = {
            "ok": True,
            "model": "opencode-go/hy4-flash",
            "provider": "opencode-go",
            "reasoning": "none",
        }

        def fake_preflight(profile, role):
            self.assertEqual((profile, role), (digest.triage_profile(), "triage-priority"))
            return guard

        def fake_runner(args, **kwargs):
            seen.append((args, kwargs))
            return mock.Mock(returncode=0, stdout="priority:high\n", stderr="")

        token = digest.choose_priority(
            "CronJobFailed", runner=fake_runner, preflight=fake_preflight
        )
        self.assertEqual(token, "priority:high")
        args, kwargs = seen[0]
        self.assertEqual(args[args.index("-m") + 1], "opencode-go/hy4-flash")
        self.assertEqual(args[args.index("--provider") + 1], "opencode-go")
        self.assertEqual(args[args.index("--reasoning") + 1], "none")
        self.assertIn("--ignore-rules", args)
        self.assertIn("--max-turns", args)
        self.assertIn("--oneshot", args)
        self.assertIn("--query-file", args)
        self.assertEqual(kwargs["timeout"], 40)

    def test_policy_refusal_returns_empty_without_provider_call(self):
        called = []

        def fail_runner(*args, **kwargs):
            called.append((args, kwargs))
            return mock.Mock(returncode=0, stdout="priority:high\n", stderr="")

        token = digest.choose_priority(
            "CronJobFailed",
            runner=fail_runner,
            preflight=lambda profile, role: {"ok": False, "reason": "usage-weekly"},
        )
        self.assertEqual(token, "")
        self.assertEqual(called, [])

        token = digest.choose_priority(
            "CronJobFailed",
            runner=fail_runner,
            preflight=lambda profile, role: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        self.assertEqual(token, "")
        self.assertEqual(called, [])


class TriageHandoffProfileTest(unittest.TestCase):
    def test_handoff_uses_the_active_app_profile_job_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch("pathlib.Path.home", return_value=home):
                digest.record_handoff("CronJobFailed", "metaboost-alpha", "2026-01-01")
                digest.record_handoff("PodCrash", "podverse-alpha", "2026-01-01")
                digest.record_handoff("OtherNamespace", "other-alpha", "2026-01-01")
                digest.record_handoff("CronJobFailed", "metaboost-alpha", "2026-01-01")
            metaboost = home / ".hermes" / "jobs" / "metaboost-triage" / "handoffs.md"
            podverse = home / ".hermes" / "jobs" / "podverse-triage" / "handoffs.md"
            self.assertTrue(metaboost.is_file())
            self.assertTrue(podverse.is_file())
            meta_text = metaboost.read_text()
            pod_text = podverse.read_text()
            self.assertIn("- CronJobFailed | metaboost-alpha | 2026-01-01", meta_text)
            self.assertNotIn("CronJobFailed", pod_text)
            self.assertIn("- PodCrash | podverse-alpha | 2026-01-01", pod_text)
            self.assertIn("- OtherNamespace | other-alpha | 2026-01-01", pod_text)
            self.assertEqual(meta_text.count("CronJobFailed"), 1)


class TriagePriorityBatchTest(unittest.TestCase):
    GUARD = {
        "ok": True,
        "model": "opencode-go/hy4-flash",
        "provider": "opencode-go",
        "reasoning": "none",
    }

    def setUp(self):
        self.reserve_patch = mock.patch.object(
            digest.model_policy,
            "reserve_model_call",
            return_value={"ok": True, "call_id": 9},
        )
        self.reserve_mock = self.reserve_patch.start()
        self.addCleanup(self.reserve_patch.stop)
        self.finish_patch = mock.patch.object(
            digest.model_policy, "finish_model_call"
        )
        self.finish_mock = self.finish_patch.start()
        self.addCleanup(self.finish_patch.stop)

    def fake_model(self, stdout, returncode=0):
        seen = {}

        def runner(args, **kwargs):
            query = Path(args[args.index("--query-file") + 1])
            seen["args"] = list(args)
            seen["prompt"] = query.read_text(encoding="utf-8")
            return mock.Mock(returncode=returncode, stdout=stdout, stderr="")

        return runner, seen

    def test_one_batched_call_for_multiple_alerts_with_hy4_policy(self):
        runner, seen = self.fake_model("priority:high\npriority:low\n")
        guard_checks = []

        def preflight(profile, role):
            guard_checks.append((profile, role))
            return self.GUARD

        result = digest.choose_priorities(
            [
                {"name": "AlertA", "namespace": "podverse-alpha"},
                {"name": "AlertB", "namespace": "podverse-alpha"},
            ],
            runner=runner,
            preflight=preflight,
        )
        self.assertEqual(
            result, {"AlertA": "priority:high", "AlertB": "priority:low"}
        )
        self.assertEqual(
            guard_checks, [("podverse-triage", "triage-priority")]
        )
        self.assertIn("opencode-go/hy4-flash", seen["args"])
        self.assertIn("--provider", seen["args"])
        self.assertEqual(
            seen["args"][seen["args"].index("--reasoning") + 1], "none"
        )
        self.assertIn("AlertA", seen["prompt"])
        self.assertIn("AlertB", seen["prompt"])
        self.reserve_mock.assert_called_once_with(
            "podverse-triage", "triage-priority"
        )
        self.finish_mock.assert_called_once_with(9, "ok")

    def test_invalid_empty_and_failed_output_fall_back_to_medium(self):
        for stdout, returncode, outcome in (
            ("garbage text\n", 0, "ok"),
            ("", 0, "ok"),
            ("priority:high\n", 1, "failed"),
        ):
            with self.subTest(stdout=stdout, returncode=returncode):
                self.finish_mock.reset_mock()
                runner, _seen = self.fake_model(stdout, returncode=returncode)
                result = digest.choose_priorities(
                    [
                        {"name": "AlertA", "namespace": "podverse-alpha"},
                        {"name": "AlertB", "namespace": "podverse-alpha"},
                    ],
                    runner=runner,
                    preflight=lambda profile, role: self.GUARD,
                )
                self.assertEqual(
                    result,
                    {
                        "AlertA": "priority:medium",
                        "AlertB": "priority:medium",
                    },
                )
                self.finish_mock.assert_called_once_with(9, outcome)

    def test_argo_app_degraded_is_never_low(self):
        runner, _seen = self.fake_model("priority:low\npriority:low\n")
        result = digest.choose_priorities(
            [
                {"name": "ArgoAppDegraded", "namespace": "podverse-alpha"},
                {"name": "OtherAlert", "namespace": "podverse-alpha"},
            ],
            runner=runner,
            preflight=lambda profile, role: self.GUARD,
        )
        self.assertEqual(
            result,
            {
                "ArgoAppDegraded": "priority:medium",
                "OtherAlert": "priority:low",
            },
        )

    def test_no_new_alerts_or_no_targets_makes_zero_model_calls(self):
        runner, _seen = self.fake_model("priority:high\n")
        self.assertEqual(
            digest.choose_priorities([], runner=runner), {}
        )
        self.assertEqual(
            digest.priorities_for(
                [
                    "PodverseDeployWaitingOnMigration  podverse-alpha  2026-01-01",
                    "ArgoAppDegraded  podverse-alpha  2026-01-01",
                ],
                "podverse-alpha",
                runner=runner,
            ),
            {},
        )
        self.reserve_mock.assert_not_called()
        self.finish_mock.assert_not_called()

    def test_at_most_five_alerts_are_batched(self):
        alerts = [
            {"name": "Alert" + str(index), "namespace": "podverse-alpha"}
            for index in range(6)
        ]
        runner, seen = self.fake_model(
            "\n".join(["priority:medium"] * 5) + "\n"
        )
        result = digest.choose_priorities(
            alerts,
            runner=runner,
            preflight=lambda profile, role: self.GUARD,
        )
        self.assertEqual(len(result), 5)
        self.assertNotIn("Alert5", seen["prompt"])

    def test_main_quietly_skips_on_usage_ceiling_without_advancing_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_cursor = digest.CURSOR
            old_topic = digest.topic_url
            old_fetch = digest.fetch_messages
            old_digest = digest.digest
            old_draft = digest.draft_namespace
            old_record = digest._record_queue_skip
            old_preflight = digest.model_policy.preflight
            digest.CURSOR = root / "ntfy-cursor.json"
            digest.topic_url = lambda: "https://example.invalid/topic"
            digest.fetch_messages = lambda base, since: []
            digest.digest = lambda messages, state: (
                {"last_id": "1", "open": []},
                ["AlertA  podverse-alpha  2026-01-01"],
            )
            digest.draft_namespace = lambda: "podverse-alpha"
            digest._record_queue_skip = mock.Mock()
            digest.model_policy.preflight = lambda profile, role: {
                "ok": False,
                "reason": "usage-weekly",
            }
            try:
                with mock.patch.dict(
                    os.environ, {"PASSIVE_QUEUE_BYPASS": "1"}, clear=False
                ), mock.patch.object(digest.subprocess, "run") as run:
                    out = io.StringIO()
                    with redirect_stdout(out):
                        code = digest.main([])
                self.assertEqual(code, 0)
                self.assertEqual(out.getvalue(), "")
                self.assertFalse(digest.CURSOR.exists())
                self.assertFalse(run.called)
                digest._record_queue_skip.assert_called_once_with(
                    "podverse-triage", "usage-weekly"
                )
            finally:
                digest.model_policy.preflight = old_preflight
                digest.CURSOR = old_cursor
                digest.topic_url = old_topic
                digest.fetch_messages = old_fetch
                digest.digest = old_digest
                digest.draft_namespace = old_draft
                digest._record_queue_skip = old_record


class TriageQueueIntegrationTest(unittest.TestCase):
    def test_missing_queue_script_fails_closed_without_fetching(self):
        with mock.patch.dict(
            os.environ,
            {
                "PASSIVE_QUEUE_ACTIVE": "",
                "PASSIVE_QUEUE_BYPASS": "",
                "PASSIVE_QUEUE_SCRIPT": "",
            },
            clear=False,
        ), mock.patch.object(digest, "fetch_messages") as fetch:
            err = io.StringIO()
            with redirect_stderr(err):
                code = digest.main()
        self.assertEqual(code, 2)
        self.assertIn("passive queue is not configured", err.getvalue())
        fetch.assert_not_called()

    def test_reexecs_through_queue_with_triage_key_priority_and_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "queue.py"
            script.write_text("# queue\n", encoding="utf-8")
            with mock.patch.dict(
                os.environ,
                {
                    "PASSIVE_QUEUE_ACTIVE": "",
                    "PASSIVE_QUEUE_BYPASS": "",
                    "PASSIVE_QUEUE_SCRIPT": str(script),
                },
                clear=False,
            ), mock.patch.object(
                digest.subprocess,
                "run",
                return_value=mock.Mock(returncode=0),
            ) as subprocess_run:
                code = digest.main([])
        self.assertEqual(code, 0)
        command = subprocess_run.call_args.args[0]
        self.assertEqual(command[:3], [sys.executable, str(script), "run"])
        self.assertEqual(
            command[command.index("--key") + 1], "podverse-triage"
        )
        self.assertEqual(command[command.index("--priority") + 1], "0")
        self.assertEqual(command[command.index("--max-wait") + 1], "120")
        self.assertIn("--", command)
        self.assertEqual(command[command.index("--") + 1], sys.executable)


if __name__ == "__main__":
    unittest.main()
