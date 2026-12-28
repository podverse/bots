"""Tests for the single-flight passive queue."""

import json
import os
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUEUE_SCRIPT = HERE / "queue.py"


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "queue-state"
        self.env = os.environ.copy()
        self.env["PASSIVE_QUEUE_DIR"] = str(self.state)
        self.env["PASSIVE_QUEUE_SCRIPT"] = str(QUEUE_SCRIPT)
        self.env.pop("PASSIVE_QUEUE_ACTIVE", None)
        self.env.pop("PASSIVE_QUEUE_BYPASS", None)

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, args, env=None, timeout=10):
        return subprocess.run(
            [sys.executable, str(QUEUE_SCRIPT), *args],
            env=env or self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def start(self, key, command, priority=1, max_wait=5, ttl=None, env=None):
        args = [
            sys.executable,
            str(QUEUE_SCRIPT),
            "run",
            "--key",
            key,
            "--priority",
            str(priority),
            "--max-wait",
            str(max_wait),
        ]
        if ttl is not None:
            args.extend(["--ttl", str(ttl)])
        args.extend(["--", *command])
        return subprocess.Popen(
            args,
            env=env or self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def status(self, env=None):
        done = self.cli(["status", "--json"], env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def wait_status(self, predicate, timeout=6, env=None):
        deadline = time.monotonic() + timeout
        snapshot = None
        while time.monotonic() < deadline:
            snapshot = self.status(env=env)
            if predicate(snapshot):
                return snapshot
            time.sleep(0.05)
        self.fail("queue status condition not reached: " + repr(snapshot))

    def holder_command(self, release_file, started_file=None):
        code = (
            "import pathlib, sys, time\n"
            "p = pathlib.Path(sys.argv[1])\n"
            "s = pathlib.Path(sys.argv[2])\n"
            "if s is not None: s.write_text('started')\n"
            "while not p.exists(): time.sleep(0.02)\n"
        )
        return [sys.executable, "-c", code, str(release_file), str(started_file or self.root / "unused")]

    def append_command(self, log_file, label, delay=0.0):
        code = (
            "import pathlib, sys, time\n"
            "p = pathlib.Path(sys.argv[1])\n"
            "with p.open('a') as handle: handle.write(sys.argv[2] + '\\n')\n"
            "time.sleep(float(sys.argv[3]))\n"
        )
        return [sys.executable, "-c", code, str(log_file), label, str(delay)]

    def write_command(self, marker, content="ran"):
        code = (
            "import pathlib, sys\n"
            "pathlib.Path(sys.argv[1]).write_text(sys.argv[2])\n"
        )
        return [sys.executable, "-c", code, str(marker), content]

    def test_child_env_modes_and_status(self):
        env_file = self.root / "env.json"
        code = (
            "import json, os, pathlib, sys\n"
            "keys = ('PASSIVE_QUEUE_ACTIVE', 'PASSIVE_QUEUE_KEY', 'PASSIVE_QUEUE_DIR')\n"
            "pathlib.Path(sys.argv[1]).write_text(json.dumps({k: os.environ.get(k) for k in keys}))\n"
        )
        done = self.cli(
            [
                "run",
                "--key",
                "podverse-docs-sync",
                "--priority",
                "1",
                "--max-wait",
                "5",
                "--",
                sys.executable,
                "-c",
                code,
                str(env_file),
            ]
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, "")
        payload = json.loads(env_file.read_text())
        self.assertEqual(payload["PASSIVE_QUEUE_ACTIVE"], "1")
        self.assertEqual(payload["PASSIVE_QUEUE_KEY"], "podverse-docs-sync")
        self.assertEqual(payload["PASSIVE_QUEUE_DIR"], str(self.state))
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o700)
        self.assertEqual(
            stat.S_IMODE(os.stat(self.state / "queue.sqlite3").st_mode), 0o600
        )
        snapshot = self.status()
        self.assertEqual(snapshot["pending"], 0)
        self.assertEqual(snapshot["running"], 0)
        self.assertEqual(snapshot["max_pending"], 8)
        self.assertEqual(snapshot["recent_skips"][0]["reason"], "completed")
        self.assertEqual(snapshot["recent_skips"][0]["exit_code"], 0)

    def test_two_concurrent_jobs_are_serialized(self):
        log = self.root / "order.log"
        first = self.append_command(log, "first", delay=0.7)
        second = self.append_command(log, "second")
        p1 = self.start("podverse-docs-sync", first)
        self.wait_status(lambda s: s["running"] == 1)
        p2 = self.start("podverse-test-gaps", second)
        self.assertEqual(p1.wait(timeout=8), 0)
        self.assertEqual(p2.wait(timeout=8), 0)
        self.assertEqual(log.read_text().splitlines(), ["first", "second"])

    def test_duplicate_key_coalesces_quietly(self):
        release = self.root / "release"
        holder = self.start("podverse-triage", self.holder_command(release))
        try:
            self.wait_status(lambda s: s["running"] == 1)
            marker = self.root / "duplicate.marker"
            done = self.cli(
                [
                    "run",
                    "--key",
                    "podverse-triage",
                    "--priority",
                    "0",
                    "--max-wait",
                    "5",
                    "--",
                    *self.write_command(marker),
                ]
            )
            self.assertEqual(done.returncode, 0)
            self.assertEqual(done.stdout, "")
            self.assertEqual(done.stderr, "")
            self.assertFalse(marker.exists())
            snapshot = self.status()
            self.assertEqual(snapshot["running"], 1)
            self.assertEqual(snapshot["recent_skips"][0]["reason"], "coalesced")
        finally:
            release.write_text("go")
            self.assertEqual(holder.wait(timeout=8), 0)

    def test_pending_max_rejects_extra_with_exit_zero(self):
        env = self.env.copy()
        env["PASSIVE_QUEUE_MAX_PENDING"] = "1"
        release = self.root / "release"
        holder = self.start("holder", self.holder_command(release), env=env)
        try:
            self.wait_status(lambda s: s["running"] == 1, env=env)
            marker1 = self.root / "one.marker"
            waiter1 = self.start(
                "job-one", self.write_command(marker1), max_wait=5, env=env
            )
            self.wait_status(lambda s: s["pending"] == 1, env=env)
            marker2 = self.root / "two.marker"
            done = self.cli(
                [
                    "run",
                    "--key",
                    "job-two",
                    "--priority",
                    "1",
                    "--max-wait",
                    "5",
                    "--",
                    *self.write_command(marker2),
                ],
                env=env,
            )
            self.assertEqual(done.returncode, 0)
            self.assertEqual(done.stdout, "")
            self.assertEqual(done.stderr, "")
            self.assertFalse(marker2.exists())
            snapshot = self.status(env=env)
            self.assertEqual(snapshot["recent_skips"][0]["reason"], "queue-full")
            release.write_text("go")
            self.assertEqual(holder.wait(timeout=8), 0)
            self.assertEqual(waiter1.wait(timeout=8), 0)
            self.assertTrue(marker1.exists())
        finally:
            if holder.poll() is None:
                release.write_text("go")
                holder.wait(timeout=8)

    def test_priority_then_fifo_order(self):
        release = self.root / "release"
        log = self.root / "order.log"
        holder = self.start("holder", self.holder_command(release))
        processes = []
        try:
            self.wait_status(lambda s: s["running"] == 1)
            processes.append(
                self.start("p1a", self.append_command(log, "p1a"), priority=1)
            )
            self.wait_status(lambda s: s["pending"] == 1)
            processes.append(
                self.start("p0", self.append_command(log, "p0"), priority=0)
            )
            self.wait_status(lambda s: s["pending"] == 2)
            processes.append(
                self.start("p1b", self.append_command(log, "p1b"), priority=1)
            )
            self.wait_status(lambda s: s["pending"] == 3)
            release.write_text("go")
            self.assertEqual(holder.wait(timeout=8), 0)
            for process in processes:
                self.assertEqual(process.wait(timeout=8), 0)
            self.assertEqual(log.read_text().splitlines(), ["p0", "p1a", "p1b"])
        finally:
            release.write_text("go")
            if holder.poll() is None:
                holder.wait(timeout=8)
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)

    def test_max_wait_timeout_and_ttl_expiry_exit_zero(self):
        release = self.root / "release"
        holder = self.start("holder", self.holder_command(release))
        try:
            self.wait_status(lambda s: s["running"] == 1)
            marker = self.root / "timeout.marker"
            started = time.monotonic()
            done = self.cli(
                [
                    "run",
                    "--key",
                    "wait-timeout",
                    "--priority",
                    "1",
                    "--max-wait",
                    "1",
                    "--",
                    *self.write_command(marker),
                ],
                timeout=6,
            )
            elapsed = time.monotonic() - started
            self.assertEqual(done.returncode, 0)
            self.assertEqual(done.stdout, "")
            self.assertFalse(marker.exists())
            self.assertLess(elapsed, 4)
            snapshot = self.status()
            self.assertEqual(snapshot["pending"], 0)
            self.assertEqual(snapshot["recent_skips"][0]["reason"], "queue-timeout")

            marker2 = self.root / "ttl.marker"
            done = self.cli(
                [
                    "run",
                    "--key",
                    "ttl-expiry",
                    "--priority",
                    "1",
                    "--max-wait",
                    "5",
                    "--ttl",
                    "1",
                    "--",
                    *self.write_command(marker2),
                ],
                timeout=6,
            )
            self.assertEqual(done.returncode, 0)
            self.assertFalse(marker2.exists())
            snapshot = self.status()
            self.assertEqual(snapshot["pending"], 0)
            self.assertEqual(snapshot["recent_skips"][0]["reason"], "expired")
        finally:
            release.write_text("go")
            if holder.poll() is None:
                self.assertEqual(holder.wait(timeout=8), 0)

    def test_killed_holder_with_stale_lock_is_reclaimed(self):
        code = (
            "import pathlib, sys, time\n"
            "pathlib.Path(sys.argv[1]).write_text(str(__import__('os').getpid()))\n"
            "time.sleep(30)\n"
        )
        child_pid_file = self.root / "child.pid"
        holder = subprocess.Popen(
            [
                sys.executable,
                str(QUEUE_SCRIPT),
                "run",
                "--key",
                "crash-holder",
                "--priority",
                "1",
                "--max-wait",
                "5",
                "--",
                sys.executable,
                "-c",
                code,
                str(child_pid_file),
            ],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            self.wait_status(lambda s: s["running"] == 1)
            self.wait_for_file(child_pid_file)
            os.killpg(os.getpgid(holder.pid), signal.SIGKILL)
            holder.wait(timeout=5)
            snapshot = self.status()
            self.assertEqual(snapshot["running"], 1)
            marker = self.root / "after-crash.marker"
            started = time.monotonic()
            done = self.cli(
                [
                    "run",
                    "--key",
                    "after-crash",
                    "--priority",
                    "1",
                    "--max-wait",
                    "5",
                    "--",
                    *self.write_command(marker),
                ],
                timeout=8,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue(marker.exists())
            self.assertLess(time.monotonic() - started, 4)
            snapshot = self.status()
            self.assertEqual(snapshot["running"], 0)
            self.assertEqual(snapshot["pending"], 0)
        finally:
            if holder.poll() is None:
                os.killpg(os.getpgid(holder.pid), signal.SIGKILL)
                holder.wait(timeout=5)

    def wait_for_file(self, path, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.exists() and path.read_text().strip():
                return
            time.sleep(0.02)
        self.fail("file was not written: " + str(path))

    def test_failure_exit_code_propagates(self):
        done = self.cli(
            [
                "run",
                "--key",
                "failing",
                "--priority",
                "1",
                "--max-wait",
                "5",
                "--",
                sys.executable,
                "-c",
                "import sys; sys.exit(7)",
            ]
        )
        self.assertEqual(done.returncode, 7)
        snapshot = self.status()
        self.assertEqual(snapshot["recent_skips"][0]["reason"], "completed")
        self.assertEqual(snapshot["recent_skips"][0]["exit_code"], 7)
        self.assertEqual(snapshot["pending"], 0)
        self.assertEqual(snapshot["running"], 0)

    def test_no_secret_values_in_database_or_status(self):
        secret = "super-secret-value-123"
        env = self.env.copy()
        env["SECRET_VALUE"] = secret
        done = self.cli(
            [
                "run",
                "--key",
                "secret-check",
                "--priority",
                "1",
                "--max-wait",
                "5",
                "--",
                sys.executable,
                "-c",
                "import sys; sys.exit(0)",
                secret,
            ],
            env=env,
        )
        self.assertEqual(done.returncode, 0)
        status = self.cli(["status", "--json"], env=env)
        self.assertNotIn(secret, done.stdout + done.stderr + status.stdout)
        for path in self.state.glob("queue.sqlite3*"):
            self.assertNotIn(secret.encode(), path.read_bytes())

    def test_clear_stale_keeps_live_entries_and_removes_expired(self):
        release = self.root / "release"
        holder = self.start("live-holder", self.holder_command(release))
        waiter = None
        try:
            self.wait_status(lambda s: s["running"] == 1)
            marker = self.root / "live.marker"
            waiter = self.start("live-waiter", self.write_command(marker), max_wait=5)
            self.wait_status(lambda s: s["pending"] == 1)
            done = self.cli(["clear-stale"])
            self.assertEqual(done.returncode, 0, done.stderr)
            result = json.loads(done.stdout)
            self.assertEqual(result, {"removed_pending": 0, "removed_running": 0})
            snapshot = self.status()
            self.assertEqual(snapshot["running"], 1)
            self.assertEqual(snapshot["pending"], 1)
            release.write_text("go")
            self.assertEqual(holder.wait(timeout=8), 0)
            self.assertEqual(waiter.wait(timeout=8), 0)
            self.assertTrue(marker.exists())
        finally:
            release.write_text("go")
            if holder.poll() is None:
                holder.wait(timeout=8)
            if waiter is not None and waiter.poll() is None:
                waiter.kill()
                waiter.wait(timeout=5)

    def test_invalid_configuration_fails_safely(self):
        env = self.env.copy()
        env["PASSIVE_QUEUE_MAX_PENDING"] = "0"
        marker = self.root / "bad-config.marker"
        done = self.cli(
            [
                "run",
                "--key",
                "bad-config",
                "--priority",
                "1",
                "--max-wait",
                "5",
                "--",
                *self.write_command(marker),
            ],
            env=env,
        )
        self.assertEqual(done.returncode, 2)
        self.assertFalse(marker.exists())
        self.assertIn("PASSIVE_QUEUE_MAX_PENDING", done.stderr)


if __name__ == "__main__":
    unittest.main()
