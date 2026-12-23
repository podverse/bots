"""Tests for triage-digest ntfy retry and failure-notice behavior."""

import importlib.util
import io
import json
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr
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

    def tearDown(self):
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


if __name__ == "__main__":
    unittest.main()
