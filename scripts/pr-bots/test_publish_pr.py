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
                mock.patch.object(common, "check_pr_caps", return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0}) as cap, \
                mock.patch.object(common, "remote_branch_exists", return_value=False), \
                mock.patch.object(publish_pr, "ensure_pr_labels", return_value=["pr-bot", "pr-bot:code-cleaner"]) as ensure_labels, \
                mock.patch.object(publish_pr, "apply_pr_labels", return_value=["pr-bot", "pr-bot:code-cleaner"]) as apply_labels, \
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
                    repo_cap=5,
                    role_cap=2,
                )
        self.assertEqual(result["status"], "PR_OPENED")
        self.assertEqual(result["url"], "https://github.com/podverse/bots/pull/9")
        cap.assert_called_once()
        self.assertEqual(cap.call_args.kwargs["repo_cap"], 5)
        self.assertEqual(cap.call_args.kwargs["role_cap"], 2)
        ensure_labels.assert_called_once_with(
            "podverse/bots", "code-cleaner", TOKEN, api_url=common.DEFAULT_API_URL
        )
        apply_labels.assert_called_once_with(
            "podverse/bots", 9, "code-cleaner", TOKEN, api_url=common.DEFAULT_API_URL
        )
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

    def test_publish_pull_request_stops_at_cap_before_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(publish_pr, "changed_paths", return_value=["src/a.py"]), \
                mock.patch.object(common, "assert_branch_protection", return_value=True), \
                mock.patch.object(
                    common,
                    "check_pr_caps",
                    return_value={"ok": False, "reason": "repo-cap", "repo_open": 3, "role_open": 1},
                ) as cap, \
                mock.patch.object(publish_pr, "ensure_pr_labels") as ensure_labels, \
                mock.patch.object(publish_pr, "apply_pr_labels") as apply_labels, \
                mock.patch.object(common, "remote_branch_exists") as branch, \
                mock.patch.object(common, "run_git") as run_git, \
                mock.patch.object(common, "push_branch") as push, \
                mock.patch.object(publish_pr, "create_ready_pr") as create:
                with self.assertRaises(common.BotCapReached) as caught:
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
            self.assertEqual(caught.exception.reason, "repo-cap")
            self.assertEqual(caught.exception.repo_open, 3)
            self.assertEqual(caught.exception.role_open, 1)
            cap.assert_called_once()
            branch.assert_not_called()
            ensure_labels.assert_not_called()
            apply_labels.assert_not_called()
            run_git.assert_not_called()
            push.assert_not_called()
            create.assert_not_called()

    def test_publish_pull_request_branch_exists_is_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(publish_pr, "changed_paths", return_value=["src/a.py"]), \
                mock.patch.object(common, "assert_branch_protection", return_value=True), \
                mock.patch.object(common, "check_pr_caps", return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0}), \
                mock.patch.object(common, "remote_branch_exists", return_value=True), \
                mock.patch.object(publish_pr, "ensure_pr_labels") as ensure_labels, \
                mock.patch.object(common, "run_git") as run_git, \
                mock.patch.object(common, "push_branch") as push:
                with self.assertRaises(common.BotBranchExists):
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
            ensure_labels.assert_not_called()
            run_git.assert_not_called()
            push.assert_not_called()

    def test_ensure_pr_labels_creates_missing_and_skips_existing(self):
        created = []

        def fake_request(method, path, **kwargs):
            if method == "GET":
                return [{"name": "pr-bot"}]
            created.append((method, path, kwargs))
            return {"name": kwargs["body"]["name"]}

        with mock.patch.object(common, "github_request", fake_request):
            labels = publish_pr.ensure_pr_labels(
                "podverse/bots", "code-cleaner", TOKEN
            )
        self.assertEqual(labels, ["pr-bot", "pr-bot:code-cleaner"])
        self.assertEqual(len(created), 1)
        method, path, kwargs = created[0]
        self.assertEqual(method, "POST")
        self.assertEqual(path, "/repos/podverse/bots/labels")
        body = kwargs["body"]
        self.assertEqual(body["name"], "pr-bot:code-cleaner")
        self.assertTrue(body["color"])
        self.assertIn("code-cleaner", body["description"])
        self.assertNotIn(TOKEN, str(body))

    def test_ensure_pr_labels_is_idempotent_when_both_exist(self):
        with mock.patch.object(
            common,
            "github_request",
            return_value=[{"name": "pr-bot"}, {"name": "pr-bot:code-cleaner"}],
        ) as request:
            labels = publish_pr.ensure_pr_labels(
                "podverse/bots", "code-cleaner", TOKEN
            )
        self.assertEqual(labels, ["pr-bot", "pr-bot:code-cleaner"])
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args[0][0], "GET")
        self.assertEqual(
            request.call_args[0][1],
            "/repos/podverse/bots/labels?per_page=100",
        )

    def test_ensure_pr_labels_handles_create_race(self):
        responses = [
            [],
            common.BotRefusal("github api error: 422"),
            [{"name": "pr-bot"}],
            common.BotRefusal("github api error: 422"),
            [{"name": "pr-bot"}, {"name": "pr-bot:code-cleaner"}],
        ]

        def fake_request(method, path, **kwargs):
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with mock.patch.object(common, "github_request", fake_request):
            labels = publish_pr.ensure_pr_labels(
                "podverse/bots", "code-cleaner", TOKEN
            )
        self.assertEqual(labels, ["pr-bot", "pr-bot:code-cleaner"])
        self.assertEqual(responses, [])

    def test_ensure_pr_labels_fails_closed_before_push(self):
        def fake_request(method, path, **kwargs):
            if method == "GET":
                return []
            raise common.BotRefusal("github api error: 500")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(publish_pr, "changed_paths", return_value=["src/a.py"]), \
                mock.patch.object(common, "assert_branch_protection", return_value=True), \
                mock.patch.object(common, "check_pr_caps", return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0}), \
                mock.patch.object(common, "remote_branch_exists", return_value=False), \
                mock.patch.object(common, "github_request", fake_request), \
                mock.patch.object(common, "run_git") as run_git, \
                mock.patch.object(common, "push_branch") as push, \
                mock.patch.object(publish_pr, "create_ready_pr") as create:
                with self.assertRaises(common.BotRefusal) as caught:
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
            self.assertNotIn(TOKEN, str(caught.exception))
            run_git.assert_not_called()
            push.assert_not_called()
            create.assert_not_called()

    def test_apply_pr_labels_posts_both_labels(self):
        captured = {}

        def fake_request(method, path, **kwargs):
            captured.update({"method": method, "path": path, **kwargs})
            return []

        with mock.patch.object(common, "github_request", fake_request):
            labels = publish_pr.apply_pr_labels(
                "podverse/bots", 9, "code-cleaner", TOKEN
            )
        self.assertEqual(labels, ["pr-bot", "pr-bot:code-cleaner"])
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["path"], "/repos/podverse/bots/issues/9/labels")
        self.assertEqual(
            captured["body"], {"labels": ["pr-bot", "pr-bot:code-cleaner"]}
        )

    def test_label_failure_after_create_reports_only_safe_url_and_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(publish_pr, "changed_paths", return_value=["src/a.py"]), \
                mock.patch.object(common, "assert_branch_protection", return_value=True), \
                mock.patch.object(common, "check_pr_caps", return_value={"ok": True, "reason": "", "repo_open": 0, "role_open": 0}), \
                mock.patch.object(common, "remote_branch_exists", return_value=False), \
                mock.patch.object(publish_pr, "ensure_pr_labels", return_value=["pr-bot", "pr-bot:code-cleaner"]), \
                mock.patch.object(common, "run_git", return_value=mock.Mock(stdout="")), \
                mock.patch.object(common, "push_branch") as push, \
                mock.patch.object(
                    publish_pr,
                    "create_ready_pr",
                    return_value={"url": "https://github.com/podverse/bots/pull/9", "number": 9},
                ), \
                mock.patch.object(
                    publish_pr,
                    "apply_pr_labels",
                    side_effect=common.BotRefusal("github api error: 500"),
                ):
                with self.assertRaises(common.BotRefusal) as caught:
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
            message = str(caught.exception)
            self.assertIn("https://github.com/podverse/bots/pull/9", message)
            self.assertIn("github api error: 500", message)
            self.assertNotIn(TOKEN, message)
            push.assert_called_once()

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
