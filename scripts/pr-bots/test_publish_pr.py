"""Tests for ready-for-review PR publishing."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
PR_PATH = HERE / "publish_pr.py"
SPEC = importlib.util.spec_from_file_location("publish_pr", PR_PATH)
publish_pr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publish_pr)
common = publish_pr.common

TOKEN = "ghs_" + "a" * 30


class PublishPrTest(unittest.TestCase):
    def test_create_ready_pr_posts_ready_payload(self):
        captured = {}

        def fake_request(method, path, **kwargs):
            captured.update({"method": method, "path": path, **kwargs})
            return {"html_url": "https://github.com/podverse/bots/pull/7", "number": 7}

        with mock.patch.object(common, "github_request", fake_request):
            result = publish_pr.create_ready_pr(
                "podverse/bots",
                "bot/code-cleaner/tidy",
                "main",
                "Tidy helper",
                "Why this helps.",
                TOKEN,
            )
        self.assertEqual(result["number"], 7)
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["path"], "/repos/podverse/bots/pulls")
        self.assertFalse(captured["body"]["draft"])
        self.assertEqual(captured["body"]["head"], "bot/code-cleaner/tidy")
        self.assertEqual(captured["body"]["base"], "main")

    def test_create_ready_pr_refuses_secret_text(self):
        with self.assertRaises(common.RedactionError):
            publish_pr.create_ready_pr(
                "podverse/bots",
                "bot/code-cleaner/tidy",
                "main",
                "Title",
                "token=" + "secret-value",
                TOKEN,
            )

    def test_publish_pull_request_commits_and_pushes(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            created = {}

            def fake_run_git(args, cwd, env=None, timeout=300):
                calls.append(list(args))
                return mock.Mock(stdout="")

            def fake_create(repo, branch, base, title, body, token, api_url=common.DEFAULT_API_URL):
                created.update(
                    {
                        "repo": repo,
                        "branch": branch,
                        "base": base,
                        "title": title,
                        "body": body,
                        "token": token,
                    }
                )
                return {"url": "https://github.com/podverse/bots/pull/9", "number": 9}

            with mock.patch.object(publish_pr, "changed_paths", return_value=["src/app.py"]), \
                mock.patch.object(common, "assert_branch_protection", return_value=True), \
                mock.patch.object(common, "ensure_pr_cap", return_value=0) as cap, \
                mock.patch.object(common, "remote_branch_exists", return_value=False), \
                mock.patch.object(common, "run_git", side_effect=fake_run_git), \
                mock.patch.object(common, "push_branch") as push, \
                mock.patch.object(publish_pr, "create_ready_pr", side_effect=fake_create):
                result = publish_pr.publish_pull_request(
                    repo_dir=Path(tmp),
                    repo="podverse/bots",
                    role="code-cleaner",
                    slug="tidy",
                    title="Tidy helper",
                    body="Improves readability.",
                    token=TOKEN,
                    checks=["bash scripts/check-public.sh"],
                    base_branch="main",
                )
        self.assertEqual(result["status"], "PR_OPENED")
        self.assertEqual(result["url"], "https://github.com/podverse/bots/pull/9")
        cap.assert_called_once()
        push.assert_called_once()
        self.assertIn(["checkout", "-b", "bot/code-cleaner/tidy"], calls)
        self.assertIn(["add", "-A"], calls)
        self.assertEqual(calls[-1][0:2], ["commit", "-m"])
        joined = " ".join(" ".join(item) for item in calls)
        self.assertNotIn("user.name", joined)
        self.assertNotIn("--author", joined)
        self.assertIn("## Checks", created["body"])
        self.assertIn("bash scripts/check-public.sh", created["body"])
        self.assertEqual(created["token"], TOKEN)

    def test_publish_pull_request_guardrails(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(publish_pr, "changed_paths", return_value=[".env"]):
                with self.assertRaises(common.BotRefusal):
                    publish_pr.publish_pull_request(
                        Path(tmp),
                        "podverse/bots",
                        "code-cleaner",
                        "tidy",
                        "Title",
                        "Body",
                        TOKEN,
                        ["true"],
                        "main",
                    )
            with mock.patch.object(publish_pr, "changed_paths", return_value=["src/a.py"]):
                with self.assertRaises(common.RedactionError):
                    publish_pr.publish_pull_request(
                        Path(tmp),
                        "podverse/bots",
                        "code-cleaner",
                        "tidy",
                        "Title",
                        "password=value",
                        TOKEN,
                        ["true"],
                        "main",
                    )

    def test_publish_pull_request_stops_at_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(publish_pr, "changed_paths", return_value=["src/a.py"]), \
                mock.patch.object(common, "assert_branch_protection", return_value=True), \
                mock.patch.object(
                    common,
                    "ensure_pr_cap",
                    side_effect=common.BotRefusal("open PR cap reached"),
                ), \
                mock.patch.object(common, "run_git") as run_git:
                with self.assertRaises(common.BotRefusal):
                    publish_pr.publish_pull_request(
                        Path(tmp),
                        "podverse/bots",
                        "code-cleaner",
                        "tidy",
                        "Title",
                        "Body",
                        TOKEN,
                        ["true"],
                        "main",
                    )
            run_git.assert_not_called()

    def test_compose_pr_body_requires_checks_and_body(self):
        body = publish_pr.compose_pr_body("Improves readability.", "docs-sync", ["npm test"])
        self.assertIn("Improves readability.", body)
        self.assertIn("## Checks", body)
        self.assertIn("npm test", body)
        with self.assertRaises(common.BotRefusal):
            publish_pr.compose_pr_body("", "docs-sync", ["npm test"])
        with self.assertRaises(common.BotRefusal):
            publish_pr.compose_pr_body("Body", "docs-sync", [])


if __name__ == "__main__":
    unittest.main()
