"""Tests for deduped GitHub issue publishing."""

import importlib.util
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ISSUE_PATH = HERE / "publish_issue.py"
SPEC = importlib.util.spec_from_file_location("publish_issue", ISSUE_PATH)
publish_issue = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publish_issue)
common = publish_issue.common

TOKEN = "ghs_" + "a" * 30
REPO = "podverse/bots"
ROLE = "docs-sync"
FP = "docs-sync/broken-link/abc123"


class PublishIssueTest(unittest.TestCase):
    def test_create_issue_adds_marker_and_marks_state(self):
        captured = {}

        def fake_request(method, path, **kwargs):
            captured.update({"method": method, "path": path, **kwargs})
            return {"number": 12, "html_url": "https://github.com/podverse/bots/issues/12"}

        state = common.default_state()
        with mock.patch.object(publish_issue, "find_existing_issue", return_value=None), \
            mock.patch.object(common, "github_request", fake_request):
            result = publish_issue.publish_issue(
                repo=REPO,
                role=ROLE,
                title="Broken docs link",
                body="Replace the stale link.",
                fingerprint=FP,
                token=TOKEN,
                state=state,
                labels=["pr-bot"],
            )
        self.assertEqual(result["status"], "ISSUE_OPENED")
        self.assertEqual(result["number"], 12)
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["path"], "/repos/podverse/bots/issues")
        self.assertIn("<!-- pr-bot: docs-sync fingerprint: " + FP + " -->", captured["body"]["body"])
        self.assertEqual(captured["body"]["labels"], ["pr-bot"])
        self.assertIn(REPO + "|" + ROLE + "|" + FP, state["fingerprints"])

    def test_existing_open_issue_is_deduped_or_commented(self):
        existing = {
            "number": 5,
            "state": "open",
            "url": "https://github.com/podverse/bots/issues/5",
        }
        state = common.default_state()
        with mock.patch.object(publish_issue, "find_existing_issue", return_value=existing), \
            mock.patch.object(common, "github_request") as request:
            result = publish_issue.publish_issue(
                REPO, ROLE, "Title", "Body", FP, TOKEN, state=state
            )
        self.assertEqual(result["status"], "ALREADY_OPEN")
        request.assert_not_called()

        state = common.default_state()
        with mock.patch.object(publish_issue, "find_existing_issue", return_value=existing), \
            mock.patch.object(
                common,
                "github_request",
                return_value={"html_url": "https://github.com/podverse/bots/issues/5#issuecomment-1"},
            ) as request:
            result = publish_issue.publish_issue(
                REPO,
                ROLE,
                "Title",
                None,
                FP,
                TOKEN,
                comment_body="New reproduction.",
                state=state,
            )
        self.assertEqual(result["status"], "COMMENTED")
        self.assertEqual(request.call_args[0][1], "/repos/podverse/bots/issues/5/comments")
        self.assertIn(REPO + "|" + ROLE + "|" + FP, state["fingerprints"])

    def test_existing_closed_issue_is_not_reopened(self):
        existing = {
            "number": 5,
            "state": "closed",
            "url": "https://github.com/podverse/bots/issues/5",
        }
        with mock.patch.object(publish_issue, "find_existing_issue", return_value=existing), \
            mock.patch.object(common, "github_request") as request:
            result = publish_issue.publish_issue(
                REPO, ROLE, "Title", "Body", FP, TOKEN
            )
        self.assertEqual(result["status"], "EXISTING_CLOSED")
        request.assert_not_called()

    def test_secret_shaped_body_is_refused_before_search(self):
        with mock.patch.object(publish_issue, "find_existing_issue") as search:
            with self.assertRaises(common.RedactionError):
                publish_issue.publish_issue(
                    REPO, ROLE, "Title", "token=" + "secret-value", FP, TOKEN
                )
        search.assert_not_called()

    def test_cooldown_state_skips_search(self):
        state = common.default_state()
        common.mark_fingerprint(state, REPO, ROLE, FP, now=int(time.time()))
        with mock.patch.object(publish_issue, "find_existing_issue") as search:
            result = publish_issue.publish_issue(
                REPO, ROLE, "Title", "Body", FP, TOKEN, state=state
            )
        self.assertEqual(result["status"], "COOLDOWN")
        search.assert_not_called()

    def test_find_existing_issue_matches_marker_and_prefers_open(self):
        marker = publish_issue.issue_marker(ROLE, FP)
        payload = {
            "items": [
                {
                    "number": 1,
                    "state": "closed",
                    "html_url": "https://github.com/podverse/bots/issues/1",
                    "body": "old\n" + marker,
                },
                {
                    "number": 2,
                    "state": "open",
                    "html_url": "https://github.com/podverse/bots/issues/2",
                    "body": "new\n" + marker,
                },
                {
                    "number": 3,
                    "state": "open",
                    "html_url": "https://github.com/podverse/bots/pull/3",
                    "body": marker,
                    "pull_request": {"url": "x"},
                },
            ]
        }
        with mock.patch.object(common, "github_request", return_value=payload) as request:
            found = publish_issue.find_existing_issue(REPO, ROLE, FP, TOKEN)
        self.assertEqual(found["number"], 2)
        self.assertIn("/search/issues?q=", request.call_args[0][1])


if __name__ == "__main__":
    unittest.main()
