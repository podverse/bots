"""Tests for the Hermes CI test-triage digest and publishing scripts."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).with_name("test-triage-digest.py")
SPEC = importlib.util.spec_from_file_location("test_triage_digest", SCRIPT)
digest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(digest)

REPO = "podverse/podverse"


def make_summary(status, suites, failures):
    return {
        "schemaVersion": 1,
        "status": status,
        "suites": suites,
        "failures": failures,
    }


def zipped_summary(summary, path="reports/test-run-summary.json"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(path, json.dumps(summary))
    return buffer.getvalue()


def failure(fingerprint, suite="web", message="AssertionError: expected 1 to be 2"):
    return {
        "fingerprint": fingerprint,
        "suiteId": suite,
        "platform": "linux",
        "testName": "Home smoke",
        "file": "apps/web/e2e/smoke.spec.ts",
        "errorType": "assertion",
        "message": message,
        "quarantined": False,
    }


class FakeGitHub:
    def __init__(self):
        self.labels = {
            "ci-test-bot",
            "flaky-test",
            "priority:high",
            "priority:medium",
            "priority:low",
        }
        self.issues = {}
        self.comments = []
        self.next_issue = 1
        self.next_comment = 1
        self.run_sha = "fedcba9876543210fedcba9876543210fedcba98"

    def request(self, method, path, bearer, body=None, raw=False):
        if path.startswith("/installation/repositories"):
            return {"total_count": 1, "repositories": [{"full_name": REPO}]}
        if method == "GET" and path.startswith(f"/repos/{REPO}/actions/runs/"):
            run_id = path.rsplit("/", 1)[1]
            return {"id": int(run_id), "head_sha": self.run_sha}
        if path == f"/repos/{REPO}/labels" or path.startswith(f"/repos/{REPO}/labels?"):
            return [{"name": name} for name in sorted(self.labels)]
        if path.startswith(f"/repos/{REPO}/issues?"):
            query = path.split("?", 1)[1]
            params = dict(item.split("=", 1) for item in query.split("&") if "=" in item)
            label = params.get("labels")
            state = params.get("state", "open")
            items = []
            for issue in self.issues.values():
                names = [label_item["name"] for label_item in issue["labels"]]
                if label and label not in names:
                    continue
                if state != "all" and issue["state"] != state:
                    continue
                items.append(
                    {
                        "number": issue["number"],
                        "state": issue["state"],
                        "body": issue["body"],
                        "html_url": issue["html_url"],
                        "labels": issue["labels"],
                    }
                )
            return items
        if method == "POST" and path == f"/repos/{REPO}/issues":
            number = self.next_issue
            self.next_issue += 1
            labels = [{"name": name} for name in body.get("labels", [])]
            issue = {
                "number": number,
                "state": "open",
                "title": body["title"],
                "body": body["body"],
                "labels": labels,
                "html_url": f"https://github.com/{REPO}/issues/{number}",
            }
            self.issues[number] = issue
            return issue
        if method == "GET" and path.startswith(f"/repos/{REPO}/issues/"):
            number = int(path.rsplit("/", 1)[1])
            if number not in self.issues:
                raise digest.Refuse(f"GitHub API 404 for /repos/{REPO}/issues/{number}")
            issue = self.issues[number]
            return {
                "number": issue["number"],
                "state": issue["state"],
                "body": issue["body"],
                "labels": issue["labels"],
                "html_url": issue["html_url"],
            }
        if method == "POST" and path.startswith(f"/repos/{REPO}/issues/") and path.endswith("/comments"):
            number = int(path.split("/")[-2])
            if number not in self.issues:
                raise digest.Refuse(f"GitHub API 404 for /repos/{REPO}/issues/{number}")
            comment_id = self.next_comment
            self.next_comment += 1
            self.comments.append({"issue": number, "body": body["body"], "id": comment_id})
            return {"id": comment_id}
        raise AssertionError(f"unexpected request {method} {path}")


class TestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_file = self.root / "state.json"
        self.site_file = self.root / "site.json"
        self.decision_file = self.root / "decisions.json"
        self.site_file.write_text(
            json.dumps(
                {
                    "product": "podverse",
                    "repo": REPO,
                    "branch": "develop",
                    "workflows": [
                        {
                            "workflow": "nightly-e2e.yml",
                            "branch": "develop",
                            "artifact": "nightly-report",
                            "summary": "reports/test-run-summary.json",
                        },
                        {
                            "workflow": "publish-staging.yml",
                            "branch": "staging",
                            "artifact": "smoke-report",
                            "summary": "test-run-summary.json",
                        },
                    ],
                }
            )
        )
        self.env = mock.patch.dict(
            os.environ,
            {
                "TEST_TRIAGE_SITE": str(self.site_file),
                "TEST_TRIAGE_STATE_FILE": str(self.state_file),
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)
        if getattr(self, "mock_token", True):
            self.token_patch = mock.patch.object(
                digest, "github_token", lambda site: "ghs_test"
            )
            self.token_patch.start()
            self.addCleanup(self.token_patch.stop)

    def run_main(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = digest.main(argv)
        return code, out.getvalue(), err.getvalue()

    def write_decision(self, decisions):
        self.decision_file.write_text(json.dumps({"decisions": decisions}))

    def read_state(self):
        return json.loads(self.state_file.read_text())

    def write_state(self, state):
        self.state_file.write_text(json.dumps(state))

    def add_pending(
        self,
        fingerprint="test-failure/web/home-smoke/aaaaaaaaaaaa",
        kind="failure",
        head_sha="0123456789abcdef0123456789abcdef01234567",
    ):
        state = self.read_state() if self.state_file.exists() else digest.new_state()
        item = {
            "kind": kind,
            "fingerprint": fingerprint,
            "suite": "web",
            "platform": "linux",
            "test": "Home smoke",
            "file": "apps/web/e2e/smoke.spec.ts",
            "message": "AssertionError: expected 1 to be 2",
            "run_id": "101",
            "run_url": f"https://github.com/{REPO}/actions/runs/101",
            "workflow": "nightly-e2e.yml",
            "artifact": "nightly-report/reports/test-run-summary.json",
        }
        if head_sha is not None:
            item["head_sha"] = head_sha
        state["pending"][f"101:{kind}:{fingerprint}"] = item
        state["cursor"] = "2026-12-23T00:00:00Z"
        state["cursor_target"] = "2026-12-24T00:00:00Z"
        state["target_run_ids"] = ["101"]
        self.write_state(state)
        return item


class RedactionTest(unittest.TestCase):
    def test_redacts_headers_bearer_query_env_json_and_tokens(self):
        token = "ghp_" + "A" * 30
        text = (
            "Authorization: Bearer secret-value-123\n"
            "https://user:pass@example.test/path?token=abc123\n"
            "password=my-secret-value "
            '{"access_token":"other-secret"}\n'
            f"{token} failed"
        )
        redacted = digest.redact_text(text)
        for value in (
            "secret-value-123",
            "pass@example",
            "abc123",
            "my-secret-value",
            "other-secret",
            token,
        ):
            self.assertNotIn(value, redacted)
        self.assertIn("Authorization: [REDACTED]", redacted)
        self.assertIn("password=[REDACTED]", redacted)

    def test_clean_field_bounds_and_collapses(self):
        self.assertEqual(digest.clean_field("a\n\nb   c", 20), "a b c")
        self.assertTrue(digest.clean_field("x" * 50, 10).endswith("..."))
        self.assertLessEqual(len(digest.clean_field("x" * 50, 10)), 10)


class DigestTest(TestBase):
    def setUp(self):
        super().setUp()
        self.site = digest.load_site()
        self.fail_fp = "test-failure/web/home-smoke/aaaaaaaaaaaa"
        self.old_fp = "test-failure/web/old/bbbbbbbbbbbb"
        self.quarantined_fp = "test-failure/web/quar/cccccccccccc"
        self.skipped_fp = "test-failure/web/skip/dddddddddddd"
        self.fail_summary = make_summary(
            "failed",
            [{"id": "web", "status": "failed"}],
            [
                failure(
                    self.fail_fp,
                    message="AssertionError: Bearer secret-value-123 https://x.test?token=abc",
                ),
                dict(failure(self.quarantined_fp), quarantined=True),
            ],
        )
        self.pass_summary = make_summary(
            "passed", [{"id": "web", "status": "passed"}], []
        )
        self.runs = {
            "nightly-e2e.yml": [
                {
                    "id": 101,
                    "status": "completed",
                    "conclusion": "failure",
                    "head_branch": "develop",
                    "head_sha": "1111111111111111111111111111111111111111",
                    "updated_at": "2026-12-24T06:00:00Z",
                    "html_url": f"https://github.com/{REPO}/actions/runs/101",
                },
                {
                    "id": 102,
                    "status": "completed",
                    "conclusion": "success",
                    "head_branch": "develop",
                    "updated_at": "2026-12-24T07:00:00Z",
                    "html_url": f"https://github.com/{REPO}/actions/runs/102",
                },
            ],
            "publish-staging.yml": [
                {
                    "id": 103,
                    "status": "completed",
                    "conclusion": "failure",
                    "head_branch": "staging",
                    "updated_at": "2026-12-24T08:00:00Z",
                    "html_url": f"https://github.com/{REPO}/actions/runs/103",
                }
            ],
        }
        self.artifacts = {
            "101": [{"id": 1, "name": "nightly-report", "expired": False, "created_at": "2026-12-24T06:05:00Z"}],
            "102": [{"id": 2, "name": "nightly-report", "expired": False, "created_at": "2026-12-24T07:05:00Z"}],
            "103": [],
        }
        self.payloads = {
            1: zipped_summary(self.fail_summary),
            2: zipped_summary(self.pass_summary),
        }

        def fake_runs(token, site, entry, cutoff):
            return list(self.runs.get(entry["workflow"], []))

        def fake_artifacts(token, repo, run_id):
            return list(self.artifacts.get(str(run_id), []))

        def fake_download(token, repo, artifact_id):
            return self.payloads[int(artifact_id)]

        self.patches = [
            mock.patch.object(digest, "_fetch_workflow_runs", fake_runs),
            mock.patch.object(digest, "_fetch_artifacts", fake_artifacts),
            mock.patch.object(digest, "_download_artifact", fake_download),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_digest_ignores_skipped_and_quarantined_and_marks_recovery(self):
        state = digest.new_state()
        state["issues"][self.old_fp] = {
            "issue": 7,
            "workflow": "nightly-e2e.yml",
            "suite": "web",
            "platform": "linux",
            "recovered": False,
        }
        state["issues"][self.skipped_fp] = {
            "issue": 8,
            "workflow": "publish-staging.yml",
            "suite": "web",
            "platform": "linux",
            "recovered": False,
        }
        self.write_state(state)
        code, out, err = self.run_main([])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        lines = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(lines[0]["kind"], "sweep")
        self.assertEqual(lines[0]["runs_examined"], 3)
        failures = [line for line in lines if line["kind"] == "failure"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["fingerprint"], self.fail_fp)
        self.assertEqual(
            failures[0]["head_sha"], "1111111111111111111111111111111111111111"
        )
        self.assertNotIn("secret-value-123", out)
        self.assertNotIn("abc", out)
        self.assertNotIn(self.quarantined_fp, out)
        recoveries = [line for line in lines if line["kind"] == "recovered"]
        self.assertEqual([line["fingerprint"] for line in recoveries], [self.old_fp])
        self.assertEqual(recoveries[0]["issue"], 7)
        self.assertNotIn(self.skipped_fp, [line["fingerprint"] for line in recoveries])
        saved = self.read_state()
        self.assertEqual(saved["cursor"], "")
        self.assertEqual(saved["cursor_target"], "2026-12-24T08:00:00Z")
        self.assertEqual(len(saved["pending"]), 2)

    def test_partial_decisions_keep_pending_and_full_decisions_advance_cursor(self):
        state = digest.new_state()
        state["issues"][self.old_fp] = {
            "issue": 7,
            "workflow": "nightly-e2e.yml",
            "suite": "web",
            "platform": "linux",
            "recovered": False,
        }
        self.write_state(state)
        self.assertEqual(self.run_main([])[0], 0)
        self.write_decision(
            [{"action": "skip", "fingerprint": self.fail_fp}]
        )
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn(f"SKIP: fingerprint={self.fail_fp}", out)
        saved = self.read_state()
        self.assertEqual(saved["cursor"], "")
        self.assertEqual(len(saved["pending"]), 1)
        # A second digest prints only the remaining pending item and does not
        # recreate the already-decided failure.
        code, out, err = self.run_main([])
        self.assertEqual(code, 0, err)
        lines = [json.loads(line) for line in out.splitlines()]
        kinds = [line["kind"] for line in lines]
        self.assertEqual(kinds, ["sweep", "recovered"])
        self.write_decision([{"action": "skip", "fingerprint": self.old_fp}])
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        saved = self.read_state()
        self.assertEqual(saved["pending"], {})
        self.assertEqual(saved["cursor"], "2026-12-24T08:00:00Z")
        self.assertEqual(saved["seen_run_ids"], ["103"])

    def test_dry_run_does_not_create_state(self):
        self.assertFalse(self.state_file.exists())
        code, out, err = self.run_main(["--dry-run"])
        self.assertEqual(code, 0, err)
        self.assertIn(self.fail_fp, out)
        self.assertFalse(self.state_file.exists())


class PublishTest(TestBase):
    def setUp(self):
        super().setUp()
        self.fake = FakeGitHub()
        self.api_patch = mock.patch.object(digest, "_api_request", self.fake.request)
        self.api_patch.start()
        self.addCleanup(self.api_patch.stop)

    def file_decision(self, **overrides):
        decision = {
            "action": "file",
            "fingerprint": "test-failure/web/home-smoke/aaaaaaaaaaaa",
            "title": "Home smoke fails",
            "classification": "flaky",
            "priority": "high",
            "excerpt": "AssertionError: expected 1 to be 2",
            "likely_cause": "Timing changed in the smoke fixture.",
            "code_links": [
                {
                    "path": "apps/web/e2e/smoke.spec.ts",
                    "line": 12,
                    "end_line": 20,
                    "note": "Failing assertion location",
                }
            ],
            "proposed_fix": "Fix the assertion and add a 14-day quarantine linked to #123 if it recurs.",
        }
        decision.update(overrides)
        return decision

    def test_file_creates_labeled_issue_and_advances_cursor(self):
        self.add_pending()
        self.write_decision([self.file_decision()])
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("FILED: #1", out)
        issue = self.fake.issues[1]
        labels = {label["name"] for label in issue["labels"]}
        self.assertEqual(labels, {"ci-test-bot", "priority:high", "flaky-test"})
        self.assertIn("<!-- ci-test-fingerprint: test-failure/web/home-smoke/aaaaaaaaaaaa -->", issue["body"])
        self.assertIn("`flaky` / `priority:high`", issue["body"])
        self.assertIn("https://github.com/podverse/podverse/actions/runs/101", issue["body"])
        self.assertIn("## Related code", issue["body"])
        self.assertIn(
            "https://github.com/podverse/podverse/blob/"
            "0123456789abcdef0123456789abcdef01234567/"
            "apps/web/e2e/smoke.spec.ts#L12-L20",
            issue["body"],
        )
        self.assertIn("Failing assertion location", issue["body"])
        self.assertNotIn("/blob/develop/", issue["body"])
        self.assertIn("Proposed fix", issue["body"])
        saved = self.read_state()
        self.assertEqual(saved["pending"], {})
        self.assertEqual(saved["cursor"], "2026-12-24T00:00:00Z")
        self.assertEqual(saved["issues"][self.file_decision()["fingerprint"]]["issue"], 1)

    def test_dedupe_returns_already_open_without_second_issue(self):
        self.add_pending()
        self.write_decision([self.file_decision()])
        self.assertEqual(self.run_main(["--publish", str(self.decision_file)])[0], 0)
        self.add_pending()
        self.write_decision(
            [self.file_decision(run_url="https://github.com/podverse/podverse/actions/runs/101")]
        )
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("ALREADY_OPEN: #1", out)
        self.assertEqual(len(self.fake.issues), 1)
        self.assertEqual(self.read_state()["pending"], {})

    def test_closed_existing_fingerprint_is_refused_without_comment(self):
        self.fake.issues[9] = {
            "number": 9,
            "state": "closed",
            "title": "Old",
            "body": "<!-- ci-test-fingerprint: test-failure/web/home-smoke/aaaaaaaaaaaa -->",
            "labels": [{"name": "ci-test-bot"}],
            "html_url": f"https://github.com/{REPO}/issues/9",
        }
        self.add_pending()
        self.write_decision([self.file_decision()])
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("EXISTING_CLOSED: #9", out)
        self.assertEqual(len(self.fake.issues), 1)
        self.assertEqual(self.read_state()["pending"], {})

    def test_missing_label_and_non_public_content_refuse_and_keep_pending(self):
        self.add_pending()
        self.fake.labels.remove("ci-test-bot")
        self.write_decision([self.file_decision()])
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 2)
        self.assertIn("REFUSED: missing repository labels: ci-test-bot", err)
        self.assertEqual(len(self.read_state()["pending"]), 1)
        self.fake.labels.add("ci-test-bot")
        self.write_decision([self.file_decision(excerpt="Contact person@example.com")])
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 2)
        self.assertIn("REFUSED: content looks non-public", err)
        self.assertEqual(len(self.read_state()["pending"]), 1)
        self.assertEqual(len(self.fake.issues), 0)

    def test_code_links_fall_back_to_run_commit_when_pending_has_no_sha(self):
        self.add_pending(head_sha=None)
        self.write_decision([self.file_decision()])
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("FILED: #1", out)
        body = self.fake.issues[1]["body"]
        self.assertIn(
            "https://github.com/podverse/podverse/blob/"
            f"{self.fake.run_sha}/apps/web/e2e/smoke.spec.ts#L12-L20",
            body,
        )

    def test_invalid_code_links_refuse_and_keep_pending(self):
        self.add_pending()
        cases = (
            {"code_links": []},
            {"code_links": [{"path": "../secrets.txt"}]},
            {"code_links": [{"path": "/etc/passwd"}]},
            {"code_links": [{"path": "apps/web/e2e/smoke.spec.ts", "line": 0}]},
            {
                "code_links": [
                    {
                        "path": "apps/web/e2e/smoke.spec.ts",
                        "end_line": 20,
                    }
                ]
            },
            {
                "code_links": [
                    {
                        "path": "apps/web/e2e/smoke.spec.ts",
                        "note": "two\nlines",
                    }
                ]
            },
            {
                "code_links": [
                    {"path": f"apps/web/file{index}.ts"}
                    for index in range(digest.MAX_CODE_LINKS + 1)
                ]
            },
        )
        for overrides in cases:
            self.write_decision([self.file_decision(**overrides)])
            code, out, err = self.run_main(["--publish", str(self.decision_file)])
            self.assertEqual(code, 2, (overrides, out, err))
            self.assertIn("REFUSED: decision code_links", err)
            self.assertEqual(len(self.read_state()["pending"]), 1)
            self.assertEqual(self.fake.issues, {})

    def test_grouped_root_cause_issue_carries_all_markers_and_dedupe(self):
        primary = "test-failure/api-integration/group-one/aaaaaaaaaaaa"
        related = "test-failure/api-integration/group-two/bbbbbbbbbbbb"
        self.add_pending(primary)
        self.add_pending(related)
        decision = self.file_decision(
            fingerprint=primary,
            title="Shared root cause",
            classification="product-bug",
            priority="medium",
            related_fingerprints=[related],
        )
        self.write_decision([decision])
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("FILED: #1", out)
        issue = self.fake.issues[1]
        self.assertIn(digest._marker(primary), issue["body"])
        self.assertIn(digest._marker(related), issue["body"])
        saved = self.read_state()
        self.assertEqual(saved["pending"], {})
        self.assertEqual(saved["issues"][primary]["issue"], 1)
        self.assertEqual(saved["issues"][related]["issue"], 1)
        self.add_pending(related)
        self.write_decision(
            [
                self.file_decision(
                    fingerprint=related,
                    run_url="https://github.com/podverse/podverse/actions/runs/101",
                )
            ]
        )
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("ALREADY_OPEN: #1", out)
        self.assertEqual(len(self.fake.issues), 1)

    def test_private_and_handoff_stay_outside_issue_and_output(self):
        fp1 = "test-failure/web/home-smoke/aaaaaaaaaaaa"
        fp2 = "test-failure/api/private/bbbbbbbbbbbb"
        self.add_pending(fp1)
        self.add_pending(fp2)
        self.write_decision(
            [
                {
                    "action": "private",
                    "fingerprint": fp1,
                    "classification": "infra",
                    "note": "internal host secret token=abc123",
                },
                {
                    "action": "handoff",
                    "fingerprint": fp2,
                    "classification": "infra",
                    "title": "Check the nightly runner",
                    "note": "Runner clock drift.",
                },
            ]
        )
        code, out, err = self.run_main(["--publish", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertNotIn("internal host", out)
        self.assertNotIn("abc123", out)
        self.assertIn("PRIVATE: fingerprint=" + fp1, out)
        self.assertIn("HANDOFF: fingerprint=" + fp2 + " title=Check the nightly runner", out)
        private_path = self.root / "private-findings.md"
        handoff_path = self.root / "handoffs.md"
        self.assertTrue(private_path.is_file())
        self.assertTrue(handoff_path.is_file())
        self.assertEqual(private_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(handoff_path.stat().st_mode & 0o777, 0o600)
        self.assertIn("token=[REDACTED]", private_path.read_text())
        self.assertNotIn("abc123", private_path.read_text())
        self.assertEqual(self.read_state()["pending"], {})


class CommentTest(TestBase):
    def setUp(self):
        super().setUp()
        self.fake = FakeGitHub()
        self.api_patch = mock.patch.object(digest, "_api_request", self.fake.request)
        self.api_patch.start()
        self.addCleanup(self.api_patch.stop)
        self.fp = "test-failure/web/home-smoke/aaaaaaaaaaaa"
        state = digest.new_state()
        state["issues"][self.fp] = {
            "issue": 5,
            "workflow": "nightly-e2e.yml",
            "suite": "web",
            "platform": "linux",
            "recovered": False,
        }
        self.write_state(state)
        self.make_issue()

    def make_issue(self, state="open", labels=None):
        if labels is None:
            labels = ["ci-test-bot", "priority:high"]
        self.fake.issues[5] = {
            "number": 5,
            "state": state,
            "title": "Home smoke",
            "body": f"Body\n<!-- ci-test-fingerprint: {self.fp} -->",
            "labels": [{"name": name} for name in labels],
            "html_url": f"https://github.com/{REPO}/issues/5",
        }

    def comment_decision(self, reason, body, issue=5, **overrides):
        decision = {
            "action": "comment",
            "fingerprint": self.fp,
            "issue": issue,
            "reason": reason,
            "body": body,
        }
        decision.update(overrides)
        return decision

    def test_changed_recovered_and_still_broken_limits(self):
        self.add_pending(self.fp)
        self.write_decision([self.comment_decision("changed", "New error detail.")])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("COMMENTED: #5", out)
        self.assertEqual(len(self.fake.comments), 1)

        self.add_pending(self.fp)
        self.write_decision([self.comment_decision("changed", "New error detail.")])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("SKIP: fingerprint=" + self.fp + " reason=unchanged-body", out)
        self.assertEqual(len(self.fake.comments), 1)

        self.add_pending(self.fp)
        self.write_decision([self.comment_decision("recovered", "Recovered.")])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("COMMENTED: #5", out)
        self.assertEqual(len(self.fake.comments), 2)
        self.assertTrue(self.read_state()["issues"][self.fp]["recovered"])

        self.add_pending(self.fp)
        self.write_decision([self.comment_decision("recovered", "Recovered.")])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("reason=already-recovered", out)
        self.assertEqual(len(self.fake.comments), 2)

        state = self.read_state()
        state["comments"][self.fp]["last_reason"] = "changed"
        state["comments"][self.fp]["last_comment_epoch"] = int(time.time()) - 100
        self.write_state(state)
        self.add_pending(self.fp)
        self.write_decision([self.comment_decision("still-broken", "Still broken.")])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("reason=still-broken-limit", out)
        self.assertEqual(len(self.fake.comments), 2)

        state = self.read_state()
        state["comments"][self.fp]["last_comment_epoch"] = int(time.time()) - 4000
        self.write_state(state)
        self.add_pending(self.fp)
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("COMMENTED: #5", out)
        self.assertEqual(len(self.fake.comments), 3)

        self.make_issue(labels=["ci-test-bot", "priority:medium"])
        state = self.read_state()
        state["comments"][self.fp]["last_reason"] = "changed"
        state["comments"][self.fp]["last_comment_epoch"] = int(time.time()) - 4000
        self.write_state(state)
        self.add_pending(self.fp)
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("reason=still-broken-limit", out)
        self.assertEqual(len(self.fake.comments), 3)

        state = self.read_state()
        state["comments"][self.fp]["last_comment_epoch"] = int(time.time()) - 90000
        self.write_state(state)
        self.add_pending(self.fp)
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("COMMENTED: #5", out)
        self.assertEqual(len(self.fake.comments), 4)

    def test_closed_issue_is_never_commented(self):
        self.make_issue(state="closed")
        self.add_pending(self.fp)
        self.write_decision([self.comment_decision("changed", "New detail.")])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("SKIP: closed issue #5", out)
        self.assertEqual(self.fake.comments, [])
        saved = self.read_state()
        self.assertTrue(saved["issues"][self.fp]["recovered"])
        self.assertEqual(saved["pending"], {})

    def test_missing_label_marker_and_non_public_body_refuse(self):
        self.make_issue(labels=["priority:high"])
        self.add_pending(self.fp)
        self.write_decision([self.comment_decision("changed", "New detail.")])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 2)
        self.assertIn("REFUSED: issue is not labeled ci-test-bot", err)
        self.assertEqual(len(self.read_state()["pending"]), 1)
        self.assertEqual(self.fake.comments, [])

        self.make_issue()
        self.fake.issues[5]["body"] = "Body without marker"
        self.write_decision([self.comment_decision("changed", "New detail.")])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 2)
        self.assertIn("REFUSED: issue fingerprint marker does not match", err)

        self.make_issue()
        self.write_decision([self.comment_decision("changed", "Email user@example.com")])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 2)
        self.assertIn("REFUSED: content looks non-public", err)
        self.assertEqual(self.fake.comments, [])

    def test_resolves_open_issue_by_fingerprint_when_issue_omitted(self):
        self.add_pending(self.fp)
        self.write_decision([self.comment_decision("changed", "New detail.", issue=None)])
        code, out, err = self.run_main(["--comment", str(self.decision_file)])
        self.assertEqual(code, 0, err)
        self.assertIn("COMMENTED: #5", out)
        self.assertEqual(len(self.fake.comments), 1)


class SafetyTest(TestBase):
    mock_token = False

    def test_redirect_handler_strips_auth_only_across_hosts(self):
        handler = digest._SafeRedirectHandler()
        original = urllib.request.Request(
            "https://api.github.com/repos/podverse/podverse/actions/artifacts/1/zip",
            headers={"Authorization": "Bearer secret", "Accept": "application/json"},
        )
        redirected = handler.redirect_request(
            original,
            io.BytesIO(),
            302,
            "Found",
            {"Location": "https://productionresultssa11.blob.core.windows.net/a/zip"},
            "https://productionresultssa11.blob.core.windows.net/a/zip",
        )
        self.assertIsNotNone(redirected)
        self.assertNotIn("Authorization", {key.lower() for key in redirected.headers})
        same_host = handler.redirect_request(
            original,
            io.BytesIO(),
            302,
            "Found",
            {"Location": "https://api.github.com/other"},
            "https://api.github.com/other",
        )
        self.assertIn("Authorization", same_host.headers)

    def test_permissions_and_repository_selection(self):
        digest.check_permissions(
            {"actions": "read", "issues": "write", "metadata": "read"}, "selected"
        )
        with self.assertRaises(digest.Refuse):
            digest.check_permissions(
                {"actions": "read", "issues": "write", "metadata": "read"}, "all"
            )
        with self.assertRaises(digest.Refuse):
            digest.check_permissions(
                {"actions": "write", "issues": "write", "metadata": "read"}, "selected"
            )
        with self.assertRaises(digest.Refuse):
            digest.check_permissions(
                {
                    "actions": "read",
                    "issues": "write",
                    "metadata": "read",
                    "contents": "write",
                },
                "selected",
            )
        with self.assertRaises(digest.Refuse):
            digest.check_permissions(
                {"actions": "read", "issues": "read", "metadata": "read"}, "selected"
            )

    def test_personal_token_is_refused(self):
        with mock.patch.dict(
            os.environ,
            {"TEST_TRIAGE_GITHUB_TOKEN": "github_pat_" + "A" * 30},
            clear=False,
        ):
            with self.assertRaises(digest.Refuse):
                digest.github_token({"repo": REPO})

    def test_site_and_state_inside_repo_are_refused(self):
        repo = self.root / "repo"
        (repo / "docs").mkdir(parents=True)
        (repo / "docs" / "test-triage.md").write_text("doc\n")
        site = repo / "site.json"
        site.write_text("{}")
        with mock.patch.object(digest, "REPO_ROOT", repo):
            with self.assertRaises(digest.Refuse):
                digest.require_outside_repo(site, "site file")
            with self.assertRaises(digest.Refuse):
                digest.require_outside_repo(repo / "state.json", "state file")
            outside = self.root / "outside.json"
            self.assertEqual(digest.require_outside_repo(outside, "site file"), outside)


if __name__ == "__main__":
    unittest.main()
