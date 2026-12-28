"""Tests for the CI test-triage sweep runner."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).with_name("test-triage-sweep.py")
SPEC = importlib.util.spec_from_file_location("test_triage_sweep", SCRIPT)
sweep = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sweep)


class SweepTest(unittest.TestCase):
    def test_parse_digest_and_model_json(self):
        digest = "\n".join(
            [
                json.dumps({"kind": "sweep", "runs_examined": 4, "pending": 2}),
                json.dumps(
                    {
                        "kind": "failure",
                        "fingerprint": "test-failure/web/home/aaaaaaaaaaaa",
                        "run_id": "101",
                    }
                ),
                json.dumps(
                    {
                        "kind": "recovered",
                        "fingerprint": "test-failure/web/old/bbbbbbbbbbbb",
                        "issue": 7,
                    }
                ),
            ]
        )
        runs, pending, items = sweep._parse_digest(digest)
        self.assertEqual((runs, pending), (4, 2))
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["kind"], "failure")
        self.assertEqual(items[1]["issue"], 7)

        decisions = sweep._extract_model_json(
            'prefix\n```json\n{"decisions":[{"action":"skip","fingerprint":"x"}]}\n```\n'
            "session_id: local-abc\n"
        )
        self.assertEqual(decisions, [{"action": "skip", "fingerprint": "x"}])
        with self.assertRaises(sweep.Refuse):
            sweep._extract_model_json("not json")

    def test_prompt_requests_commit_pinned_code_links(self):
        self.assertIn('"code_links"', sweep.PROMPT)
        self.assertIn("1 to 5 key code_links", sweep.PROMPT)
        self.assertIn("commit-pinned links", sweep.PROMPT)

    def test_summary_has_counts_links_handoffs_and_no_private_text(self):
        decisions = [
            {"action": "file", "classification": "flaky"},
            {"action": "comment", "classification": "flaky"},
            {"action": "private", "classification": "infra"},
            {"action": "handoff", "classification": "infra", "title": "Runner clock"},
            {"action": "skip"},
        ]
        outputs = [
            "FILED: #12 https://github.com/podverse/podverse/issues/12 fingerprint=fp classification=flaky",
            "COMMENTED: #12 https://github.com/podverse/podverse/issues/12 fingerprint=fp2 reason=recovered",
            "PRIVATE: fingerprint=fp3 classification=infra",
            "HANDOFF: fingerprint=fp4 title=Runner clock",
            "SKIP: fingerprint=fp5",
        ]
        lines = sweep._summary(4, 5, decisions, outputs)
        text = "\n".join(lines)
        self.assertIn("examined 4 runs, 5 pending", text)
        self.assertIn("flaky=2, infra=2", text)
        self.assertIn("Issues opened (1):", text)
        self.assertIn("https://github.com/podverse/podverse/issues/12", text)
        self.assertIn("Issues updated (1):", text)
        self.assertIn("Private findings: 1.", text)
        self.assertIn("Handoffs: Runner clock.", text)
        self.assertNotIn("private-note", text)

    def test_run_sweep_empty_digest_is_silent(self):
        with mock.patch.object(sweep, "_bin_dir", return_value=Path("/tmp")), mock.patch.object(
            sweep, "_paths", return_value=(Path("/tmp/site.json"), Path("/tmp/state.json"))
        ), mock.patch.object(
            sweep.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout="", stderr=""),
        ) as run:
            self.assertEqual(sweep.run_sweep(), [])
        self.assertEqual(run.call_count, 1)

    def test_query_model_passes_explicit_policy_flags(self):
        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            captured["timeout"] = kwargs["timeout"]
            return mock.Mock(
                returncode=0,
                stdout=json.dumps({"decisions": [{"action": "skip", "fingerprint": "x"}]})
                + "\nsession_id: local\n",
                stderr="",
            )

        with mock.patch.object(sweep.subprocess, "run", side_effect=fake_run):
            decisions = sweep._query_model([{"fingerprint": "x"}])
        self.assertEqual(decisions[0]["action"], "skip")
        args = captured["args"]
        self.assertEqual(args[args.index("-m") + 1], "opencode-go/deepseek-v4.1-flash")
        self.assertEqual(args[args.index("--provider") + 1], "opencode-go")
        self.assertEqual(args[args.index("--reasoning") + 1], "high")
        self.assertIn("--ignore-rules", args)
        self.assertIn("--max-turns", args)
        self.assertIn("--oneshot", args)
        self.assertIn("--query-file", args)
        self.assertEqual(captured["timeout"], 420)

    def test_policy_refusal_stops_before_hermes_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            site = root / "site.json"
            state = root / "state.json"
            digest_out = "\n".join(
                [
                    json.dumps({"kind": "sweep", "runs_examined": 1, "pending": 1}),
                    json.dumps(
                        {
                            "kind": "failure",
                            "fingerprint": "test-failure/web/home/aaaaaaaaaaaa",
                            "run_id": "101",
                        }
                    ),
                ]
            )
            calls = []

            def fake_run(args, **kwargs):
                calls.append(args)
                if args[0] == sweep.sys.executable:
                    return mock.Mock(returncode=0, stdout=digest_out, stderr="")
                raise AssertionError(args)

            with mock.patch.object(sweep, "_bin_dir", return_value=bin_dir), mock.patch.object(
                sweep, "_paths", return_value=(site, state)
            ), mock.patch.object(sweep.subprocess, "run", side_effect=fake_run), mock.patch.object(
                sweep.model_policy,
                "preflight",
                return_value={"ok": False, "reason": "usage-weekly"},
            ), mock.patch.object(sweep, "_record_queue_skip") as record:
                self.assertEqual(sweep.run_sweep(), [])
            record.assert_called_once_with(sweep.PROFILE, "usage-weekly")
            self.assertEqual(len(calls), 1)
            self.assertFalse(any(call[0] == sweep.HERMES for call in calls))
            self.assertFalse((root / "decisions.json").exists())

    def test_run_sweep_writes_decisions_and_runs_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            state = root / "state.json"
            site = root / "site.json"
            digest_out = "\n".join(
                [
                    json.dumps({"kind": "sweep", "runs_examined": 1, "pending": 1}),
                    json.dumps(
                        {
                            "kind": "failure",
                            "fingerprint": "test-failure/web/home/aaaaaaaaaaaa",
                            "run_id": "101",
                        }
                    ),
                ]
            )
            calls = []

            def fake_run(args, **kwargs):
                calls.append(args)
                if args[0] == sweep.sys.executable:
                    return mock.Mock(returncode=0, stdout=digest_out, stderr="")
                if args[0] == sweep.HERMES:
                    return mock.Mock(
                        returncode=0,
                        stdout=json.dumps(
                            {
                                "decisions": [
                                    {
                                        "action": "file",
                                        "fingerprint": "test-failure/web/home/aaaaaaaaaaaa",
                                        "classification": "flaky",
                                    }
                                ]
                            }
                        )
                        + "\nsession_id: local-x\n",
                        stderr="",
                    )
                if args[0] == "bash" and args[1].endswith("publish-test-issue.sh"):
                    return mock.Mock(
                        returncode=0,
                        stdout="FILED: #1 https://github.com/podverse/podverse/issues/1 fingerprint=fp classification=flaky\n",
                        stderr="",
                    )
                if args[0] == "bash" and args[1].endswith("comment-test-issue.sh"):
                    return mock.Mock(returncode=0, stdout="", stderr="")
                raise AssertionError(args)

            with mock.patch.object(sweep, "_bin_dir", return_value=bin_dir), mock.patch.object(
                sweep, "_paths", return_value=(site, state)
            ), mock.patch.object(sweep.subprocess, "run", side_effect=fake_run), mock.patch.object(
                sweep.model_policy,
                "preflight",
                return_value={
                    "ok": True,
                    "model": "opencode-go/deepseek-v4.1-flash",
                    "reasoning": "high",
                    "provider": "opencode-go",
                },
            ), mock.patch.object(
                sweep.model_policy,
                "reserve_model_call",
                return_value={"ok": True, "call_id": 3},
            ), mock.patch.object(sweep.model_policy, "finish_model_call") as finish:
                lines = sweep.run_sweep()
            decision_path = root / "decisions.json"
            self.assertTrue(decision_path.is_file())
            self.assertEqual(decision_path.stat().st_mode & 0o777, 0o600)
            saved = json.loads(decision_path.read_text())
            self.assertEqual(saved["decisions"][0]["action"], "file")
            self.assertIn("Issues opened (1):", "\n".join(lines))
            self.assertEqual(len(calls), 4)
            finish.assert_called_once_with(3, "ok")
            hermes_args = [call for call in calls if call[0] == sweep.HERMES][0]
            self.assertEqual(
                hermes_args[hermes_args.index("-m") + 1],
                "opencode-go/deepseek-v4.1-flash",
            )
            self.assertEqual(hermes_args[hermes_args.index("--provider") + 1], "opencode-go")
            self.assertEqual(hermes_args[hermes_args.index("--reasoning") + 1], "high")

    def test_default_cap_is_20_between_1_and_100(self):
        self.assertEqual(sweep.DEFAULT_MAX_ITEMS, 20)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TEST_TRIAGE_MAX_ITEMS", None)
            self.assertEqual(sweep._max_items(), 20)
            os.environ["TEST_TRIAGE_MAX_ITEMS"] = "5"
            self.assertEqual(sweep._max_items(), 5)
            for bad in ("0", "101", "-1", "not-a-number"):
                os.environ["TEST_TRIAGE_MAX_ITEMS"] = bad
                with self.assertRaises(sweep.Refuse):
                    sweep._max_items()

    def test_no_pending_items_makes_no_model_or_gate_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state.json"
            site = root / "site.json"
            digest_out = json.dumps(
                {"kind": "sweep", "runs_examined": 2, "pending": 0}
            )
            with mock.patch.object(sweep, "_bin_dir", return_value=root), \
                mock.patch.object(sweep, "_paths", return_value=(site, state)), \
                mock.patch.object(
                    sweep.subprocess,
                    "run",
                    return_value=mock.Mock(
                        returncode=0, stdout=digest_out, stderr=""
                    ),
                ), mock.patch.object(sweep.model_policy, "preflight") as preflight, \
                mock.patch.object(sweep.model_policy, "reserve_model_call") as reserve, \
                mock.patch.object(sweep, "_query_model") as query:
                self.assertEqual(sweep.run_sweep(), [])
            preflight.assert_not_called()
            reserve.assert_not_called()
            query.assert_not_called()

    def test_large_digest_sends_at_most_20_oldest_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state.json"
            site = root / "site.json"
            lines = [
                json.dumps({"kind": "sweep", "runs_examined": 25, "pending": 25})
            ]
            for index in range(25):
                lines.append(
                    json.dumps(
                        {
                            "kind": "failure",
                            "fingerprint": "test-failure/web/home/%06d" % index,
                            "run_id": str(100 + index),
                        }
                    )
                )
            digest_out = "\n".join(lines)
            captured = {}

            def fake_query(items, **kwargs):
                captured["items"] = list(items)
                return [
                    {"action": "skip", "fingerprint": item["fingerprint"]}
                    for item in items
                ]

            with mock.patch.object(sweep, "_bin_dir", return_value=root), \
                mock.patch.object(sweep, "_paths", return_value=(site, state)), \
                mock.patch.object(
                    sweep.subprocess,
                    "run",
                    return_value=mock.Mock(
                        returncode=0, stdout=digest_out, stderr=""
                    ),
                ), mock.patch.object(
                    sweep.model_policy,
                    "preflight",
                    return_value={
                        "ok": True,
                        "model": "opencode-go/deepseek-v4.1-flash",
                        "reasoning": "high",
                        "provider": "opencode-go",
                    },
                ), mock.patch.object(
                    sweep.model_policy,
                    "reserve_model_call",
                    return_value={"ok": True, "call_id": 1},
                ), mock.patch.object(sweep.model_policy, "finish_model_call"), \
                mock.patch.object(sweep, "_query_model", side_effect=fake_query), \
                mock.patch.object(sweep, "_run_script", return_value=[]), \
                mock.patch.object(sweep, "_write_decisions", return_value=root / "decisions.json"), \
                mock.patch.dict(
                    os.environ, {"TEST_TRIAGE_MAX_ITEMS": ""}, clear=False
                ):
                sweep.run_sweep()
            self.assertEqual(len(captured["items"]), 20)
            self.assertEqual(
                captured["items"][0]["fingerprint"],
                "test-failure/web/home/000000",
            )
            self.assertEqual(
                captured["items"][-1]["fingerprint"],
                "test-failure/web/home/000019",
            )

    def test_budget_ceiling_blocks_silently_without_model_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state.json"
            site = root / "site.json"
            digest_out = "\n".join(
                [
                    json.dumps({"kind": "sweep", "runs_examined": 1, "pending": 1}),
                    json.dumps(
                        {
                            "kind": "failure",
                            "fingerprint": "test-failure/web/home/aaaaaaaaaaaa",
                            "run_id": "101",
                        }
                    ),
                ]
            )
            with mock.patch.object(sweep, "_bin_dir", return_value=root), \
                mock.patch.object(sweep, "_paths", return_value=(site, state)), \
                mock.patch.object(
                    sweep.subprocess,
                    "run",
                    return_value=mock.Mock(
                        returncode=0, stdout=digest_out, stderr=""
                    ),
                ), mock.patch.object(
                    sweep.model_policy,
                    "preflight",
                    return_value={
                        "ok": True,
                        "model": "opencode-go/deepseek-v4.1-flash",
                        "reasoning": "high",
                        "provider": "opencode-go",
                    },
                ), mock.patch.object(
                    sweep.model_policy,
                    "reserve_model_call",
                    return_value={"ok": False, "reason": "budget-hour"},
                ), mock.patch.object(sweep, "_record_queue_skip") as record, \
                mock.patch.object(sweep, "_query_model") as query:
                self.assertEqual(sweep.run_sweep(), [])
            query.assert_not_called()
            record.assert_called_once_with(sweep.PROFILE, "budget-hour")

    def test_main_queue_fail_closed_and_reexec(self):
        with mock.patch.dict(
            os.environ,
            {
                "PASSIVE_QUEUE_ACTIVE": "",
                "PASSIVE_QUEUE_BYPASS": "",
                "PASSIVE_QUEUE_SCRIPT": "",
            },
            clear=False,
        ):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = sweep.main()
        self.assertEqual(code, 2)
        self.assertIn("passive queue is not configured", err.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "queue.py"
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
                sweep.subprocess,
                "run",
                return_value=mock.Mock(returncode=0),
            ) as subprocess_run:
                code = sweep.main()
        self.assertEqual(code, 0)
        command = subprocess_run.call_args.args[0]
        self.assertEqual(command[:3], [sys.executable, str(script), "run"])
        self.assertEqual(
            command[command.index("--key") + 1], "podverse-ci-triage"
        )
        self.assertEqual(command[command.index("--priority") + 1], "0")
        self.assertEqual(command[command.index("--max-wait") + 1], "120")


if __name__ == "__main__":
    unittest.main()
