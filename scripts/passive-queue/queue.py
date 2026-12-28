#!/usr/bin/env python3
"""Single-flight queue for passive model-calling bot jobs.

The queue is a small SQLite database plus one advisory OS file lock in the
operator state directory. It allows only one queued child job to run at a time
across every profile on the machine, while bounding wait time and pending depth.
Queue skips are quiet: they return exit code 0 and print no output.

No command output, arguments, environment values, or secrets are stored in the
database or printed by status.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_MAX_PENDING = 8
DEFAULT_MAX_WAIT_SECONDS = 300
DEFAULT_JOB_TTL_SECONDS = 7200
DEFAULT_PRIORITY = 1
RUN_ALLOWANCE_SECONDS = 3600
POLL_INTERVAL_SECONDS = 0.2
MAX_SKIP_ROWS = 200
DB_NAME = "queue.sqlite3"
LOCK_NAME = "queue.lock"
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
REASON_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class QueueError(Exception):
    """A safe configuration or usage error. Never includes secret values."""


def state_dir(override=None):
    if override is not None:
        raw = str(override).strip()
    else:
        raw = os.environ.get("PASSIVE_QUEUE_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".hermes" / "passive-queue"


def _env_int(name, default, minimum=1):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise QueueError(name + " must be a positive integer") from None
    if value < minimum:
        raise QueueError(name + " must be a positive integer")
    return value


def max_pending():
    return _env_int("PASSIVE_QUEUE_MAX_PENDING", DEFAULT_MAX_PENDING)


def default_max_wait():
    return _env_int("PASSIVE_QUEUE_MAX_WAIT_SECONDS", DEFAULT_MAX_WAIT_SECONDS)


def default_ttl():
    return _env_int("PASSIVE_QUEUE_JOB_TTL_SECONDS", DEFAULT_JOB_TTL_SECONDS)


def default_priority():
    value = _env_int("PASSIVE_QUEUE_PRIORITY", DEFAULT_PRIORITY, minimum=0)
    if value not in (0, 1):
        raise QueueError("PASSIVE_QUEUE_PRIORITY must be 0 or 1")
    return value


def validate_key(key):
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise QueueError("queue key must be lowercase letters, digits, or hyphens")
    return key


def validate_reason(reason):
    if not isinstance(reason, str) or not REASON_RE.match(reason):
        raise QueueError("queue reason must be a safe lowercase token")
    return reason


def validate_positive(value, label):
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise QueueError(label + " must be a positive integer")
    return value


def _ensure_state_dir(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    return directory


def _db_path(directory):
    return Path(directory) / DB_NAME


def _lock_path(directory):
    return Path(directory) / LOCK_NAME


def _make_connection(directory):
    _ensure_state_dir(directory)
    path = _db_path(directory)
    last_error = None
    for _attempt in range(100):
        connection = None
        try:
            previous = os.umask(0o077)
            try:
                connection = sqlite3.connect(
                    str(path), timeout=10.0, isolation_level=None
                )
            finally:
                os.umask(previous)
            connection.row_factory = sqlite3.Row
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            connection.execute("PRAGMA busy_timeout = 5000")
            try:
                mode_row = connection.execute(
                    "PRAGMA journal_mode"
                ).fetchone()
                mode = str(mode_row[0]).lower() if mode_row else ""
                if mode != "wal":
                    connection.execute("PRAGMA journal_mode = WAL").fetchone()
            except sqlite3.OperationalError as exc:
                text = str(exc).lower()
                if "locked" not in text and "busy" not in text:
                    raise
                last_error = exc
                connection.close()
                time.sleep(0.05)
                continue
            connection.execute("PRAGMA synchronous = NORMAL")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if int(version) < 1:
                _init_schema(connection)
            for suffix in ("-wal", "-shm"):
                try:
                    os.chmod(str(path) + suffix, 0o600)
                except OSError:
                    pass
            return connection
        except sqlite3.OperationalError as exc:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
            text = str(exc).lower()
            last_error = exc
            if "locked" not in text and "busy" not in text:
                raise
            time.sleep(0.05)
    if last_error is not None:
        raise last_error
    raise sqlite3.OperationalError("database is unavailable")


def _init_schema(connection):
    statements = (
        """
        CREATE TABLE IF NOT EXISTS queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT NOT NULL,
            priority INTEGER NOT NULL CHECK (priority IN (0, 1)),
            state TEXT NOT NULL CHECK (state IN ('pending', 'running')),
            pid INTEGER,
            enqueued_at INTEGER NOT NULL,
            started_at INTEGER,
            expires_at INTEGER NOT NULL
        )
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS queue_active_key
            ON queue(key) WHERE state IN ('pending', 'running')
        """,
        """
        CREATE INDEX IF NOT EXISTS queue_state_priority
            ON queue(state, priority, id)
        """,
        """
        CREATE TABLE IF NOT EXISTS model_calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile TEXT NOT NULL,
            role TEXT NOT NULL,
            called_at INTEGER NOT NULL,
            outcome TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS model_calls_called_at
            ON model_calls(called_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS skips (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at INTEGER NOT NULL,
            reason TEXT NOT NULL,
            key TEXT,
            duration_ms INTEGER,
            exit_code INTEGER
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS skips_at ON skips(at)
        """,
    )
    connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in statements:
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 1")
        connection.execute("COMMIT")
    except Exception:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def _acquire_lock(directory):
    path = _lock_path(directory)
    descriptor = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(descriptor)
        return None
    return descriptor


def _release_lock(descriptor):
    if descriptor is None:
        return
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(descriptor)
    except OSError:
        pass


def _pid_alive(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _insert_skip(
    connection, reason, key=None, now=None, duration_ms=None, exit_code=None
):
    reason = validate_reason(reason)
    if key is not None:
        key = validate_key(key)
    moment = int(now if now is not None else time.time())
    connection.execute(
        "INSERT INTO skips (at, reason, key, duration_ms, exit_code) "
        "VALUES (?, ?, ?, ?, ?)",
        (moment, reason, key, duration_ms, exit_code),
    )
    connection.execute(
        "DELETE FROM skips WHERE id NOT IN "
        "(SELECT id FROM skips ORDER BY id DESC LIMIT ?)",
        (MAX_SKIP_ROWS,),
    )


def record_skip(
    reason,
    key=None,
    state_dir_override=None,
    duration_ms=None,
    exit_code=None,
    now=None,
):
    """Record one safe skip/audit row. Returns True when stored."""
    reason = validate_reason(reason)
    if key is not None:
        key = validate_key(key)
    directory = state_dir(state_dir_override)
    connection = _make_connection(directory)
    try:
        connection.execute("BEGIN IMMEDIATE")
        _insert_skip(
            connection,
            reason,
            key=key,
            now=now,
            duration_ms=duration_ms,
            exit_code=exit_code,
        )
        connection.execute("COMMIT")
    except sqlite3.Error:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise QueueError("queue database is unavailable") from None
    finally:
        connection.close()
    return True


def _prune_pending(connection, now):
    cursor = connection.execute(
        "DELETE FROM queue WHERE state = 'pending' AND expires_at <= ?",
        (int(now),),
    )
    return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0


def _reclaim_dead_running(connection, directory):
    """Delete running rows whose PID is dead, only while holding the global lock."""
    descriptor = _acquire_lock(directory)
    if descriptor is None:
        return 0
    removed = 0
    try:
        rows = connection.execute(
            "SELECT id, pid FROM queue WHERE state = 'running'"
        ).fetchall()
        for row in rows:
            if _pid_alive(row["pid"]):
                continue
            connection.execute("DELETE FROM queue WHERE id = ?", (row["id"],))
            removed += 1
    finally:
        _release_lock(descriptor)
    return removed


def _active_row(connection, key):
    return connection.execute(
        "SELECT id, state FROM queue WHERE key = ? "
        "AND state IN ('pending', 'running') LIMIT 1",
        (key,),
    ).fetchone()


def _insert_pending(connection, key, priority, now, expires_at):
    cursor = connection.execute(
        "INSERT INTO queue "
        "(key, priority, state, pid, enqueued_at, started_at, expires_at) "
        "VALUES (?, ?, 'pending', ?, ?, NULL, ?)",
        (key, priority, os.getpid(), int(now), int(expires_at)),
    )
    return int(cursor.lastrowid)


def _delete_own(connection, own_id):
    connection.execute(
        "DELETE FROM queue WHERE id = ? AND state IN ('pending', 'running')",
        (own_id,),
    )


def _record_own_skip_and_delete(connection, own_id, reason, key, now=None,
                                duration_ms=None, exit_code=None):
    connection.execute("BEGIN IMMEDIATE")
    try:
        _insert_skip(
            connection,
            reason,
            key=key,
            now=now,
            duration_ms=duration_ms,
            exit_code=exit_code,
        )
        _delete_own(connection, own_id)
        connection.execute("COMMIT")
    except Exception:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def _child_environment(directory, key):
    environment = os.environ.copy()
    environment["PASSIVE_QUEUE_ACTIVE"] = "1"
    environment["PASSIVE_QUEUE_KEY"] = key
    environment["PASSIVE_QUEUE_DIR"] = str(directory)
    script = Path(__file__).resolve()
    if not environment.get("PASSIVE_QUEUE_SCRIPT", "").strip():
        environment["PASSIVE_QUEUE_SCRIPT"] = str(script)
    return environment


class _Interrupted(Exception):
    def __init__(self, signum):
        super().__init__(str(signum))
        self.signum = signum


def run_job(
    key,
    priority,
    max_wait,
    ttl,
    command,
    state_dir_override=None,
    max_pending_override=None,
):
    """Run one command under the queue. Returns the child exit or 0 for a skip."""
    validate_key(key)
    if priority not in (0, 1):
        raise QueueError("priority must be 0 or 1")
    validate_positive(max_wait, "max-wait")
    validate_positive(ttl, "ttl")
    if max_pending_override is None:
        limit_pending = max_pending()
    else:
        limit_pending = validate_positive(max_pending_override, "max-pending")
    if not command:
        raise QueueError("a command is required after --")

    directory = _ensure_state_dir(state_dir(state_dir_override))
    connection = _make_connection(directory)
    lock_descriptor = None
    own_id = None
    child = None
    old_handlers = {}

    def _handle_signal(signum, _frame):
        raise _Interrupted(signum)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            old_handlers[sig] = signal.signal(sig, _handle_signal)
        except (ValueError, OSError):
            pass

    try:
        now = time.time()
        connection.execute("BEGIN IMMEDIATE")
        try:
            _prune_pending(connection, now)
            _reclaim_dead_running(connection, directory)
            if _active_row(connection, key) is not None:
                _insert_skip(connection, "coalesced", key=key, now=now)
                connection.execute("COMMIT")
                return 0
            pending_count = connection.execute(
                "SELECT COUNT(*) FROM queue WHERE state = 'pending'"
            ).fetchone()[0]
            if pending_count >= limit_pending:
                _insert_skip(connection, "queue-full", key=key, now=now)
                connection.execute("COMMIT")
                return 0
            pending_expiry = now + min(ttl, max_wait + RUN_ALLOWANCE_SECONDS)
            own_id = _insert_pending(
                connection, key, priority, now, pending_expiry
            )
            connection.execute("COMMIT")
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

        poll_started = time.monotonic()
        deadline = poll_started + max_wait
        wait_deadline_wall = now + max_wait
        row_expires_at = int(pending_expiry)
        while True:
            now = time.time()
            if time.monotonic() >= deadline or now >= row_expires_at:
                reason = (
                    "expired"
                    if row_expires_at <= wait_deadline_wall
                    and now >= row_expires_at
                    else "queue-timeout"
                )
                _record_own_skip_and_delete(
                    connection, own_id, reason, key, now=now
                )
                own_id = None
                return 0

            own_row = connection.execute(
                "SELECT id, state, expires_at FROM queue WHERE id = ?",
                (own_id,),
            ).fetchone()
            if own_row is None or own_row["state"] != "pending":
                _record_own_skip_and_delete(
                    connection, own_id, "expired", key, now=now
                )
                own_id = None
                return 0

            head = connection.execute(
                "SELECT id FROM queue WHERE state = 'pending' "
                "AND expires_at > ? ORDER BY priority ASC, id ASC LIMIT 1",
                (int(now),),
            ).fetchone()
            if head is not None and head["id"] == own_id:
                lock_descriptor = _acquire_lock(directory)
                if lock_descriptor is not None:
                    started = int(time.time())
                    connection.execute("BEGIN IMMEDIATE")
                    try:
                        _prune_pending(connection, started)
                        current = connection.execute(
                            "SELECT id, state FROM queue WHERE id = ?",
                            (own_id,),
                        ).fetchone()
                        next_head = connection.execute(
                            "SELECT id FROM queue WHERE state = 'pending' "
                            "AND expires_at > ? ORDER BY priority ASC, id ASC LIMIT 1",
                            (started,),
                        ).fetchone()
                        if (
                            current is not None
                            and current["state"] == "pending"
                            and next_head is not None
                            and next_head["id"] == own_id
                        ):
                            connection.execute(
                                "UPDATE queue SET state = 'running', pid = ?, "
                                "started_at = ?, expires_at = ? WHERE id = ?",
                                (os.getpid(), started, started + ttl, own_id),
                            )
                            connection.execute("COMMIT")
                            break
                        connection.execute("ROLLBACK")
                    except Exception:
                        try:
                            connection.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise
                    _release_lock(lock_descriptor)
                    lock_descriptor = None

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                continue
            time.sleep(min(POLL_INTERVAL_SECONDS, remaining))

        started_monotonic = time.monotonic()
        exit_code = 0
        try:
            child = subprocess.Popen(
                list(command), env=_child_environment(directory, key)
            )
            exit_code = child.wait()
        except OSError:
            exit_code = 127
            print("queue: command could not start", file=sys.stderr)
        duration_ms = max(0, int((time.monotonic() - started_monotonic) * 1000))
        child = None
        _record_own_skip_and_delete(
            connection,
            own_id,
            "completed",
            key,
            now=time.time(),
            duration_ms=duration_ms,
            exit_code=int(exit_code),
        )
        own_id = None
        return int(exit_code)

    except _Interrupted as exc:
        if child is not None:
            try:
                child.terminate()
                child.wait(timeout=5)
            except Exception:
                try:
                    child.kill()
                except Exception:
                    pass
        try:
            if own_id is not None:
                _record_own_skip_and_delete(
                    connection,
                    own_id,
                    "interrupted",
                    key,
                    now=time.time(),
                    exit_code=128 + exc.signum,
                )
                own_id = None
        except Exception:
            pass
        return 128 + exc.signum
    except KeyboardInterrupt:
        try:
            if own_id is not None:
                _record_own_skip_and_delete(
                    connection,
                    own_id,
                    "interrupted",
                    key,
                    now=time.time(),
                    exit_code=130,
                )
                own_id = None
        except Exception:
            pass
        return 130
    finally:
        if own_id is not None:
            try:
                connection.execute("BEGIN IMMEDIATE")
                _delete_own(connection, own_id)
                connection.execute("COMMIT")
            except Exception:
                try:
                    connection.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
        _release_lock(lock_descriptor)
        try:
            connection.close()
        except Exception:
            pass
        for sig, previous in old_handlers.items():
            try:
                signal.signal(sig, previous)
            except (ValueError, OSError):
                pass


def status_snapshot(state_dir_override=None):
    directory = state_dir(state_dir_override)
    connection = _make_connection(directory)
    try:
        now = int(time.time())
        pending = connection.execute(
            "SELECT COUNT(*) FROM queue WHERE state = 'pending'"
        ).fetchone()[0]
        running = connection.execute(
            "SELECT COUNT(*) FROM queue WHERE state = 'running'"
        ).fetchone()[0]
        oldest_pending = connection.execute(
            "SELECT MIN(enqueued_at) FROM queue WHERE state = 'pending'"
        ).fetchone()[0]
        oldest_running = connection.execute(
            "SELECT MIN(started_at) FROM queue WHERE state = 'running'"
        ).fetchone()[0]
        recent = connection.execute(
            "SELECT at, reason, key, duration_ms, exit_code FROM skips "
            "ORDER BY id DESC LIMIT 10"
        ).fetchall()
    finally:
        connection.close()
    result = {
        "pending": int(pending),
        "running": int(running),
        "max_pending": max_pending(),
        "oldest_pending_age_seconds": (
            max(0, now - int(oldest_pending)) if oldest_pending else 0
        ),
        "oldest_running_age_seconds": (
            max(0, now - int(oldest_running)) if oldest_running else 0
        ),
        "recent_skips": [
            {
                "at": int(row["at"]),
                "reason": row["reason"],
                "key": row["key"],
                "duration_ms": row["duration_ms"],
                "exit_code": row["exit_code"],
            }
            for row in recent
        ],
    }
    return result


def clear_stale(state_dir_override=None):
    directory = _ensure_state_dir(state_dir(state_dir_override))
    connection = _make_connection(directory)
    lock_descriptor = None
    try:
        now = int(time.time())
        connection.execute("BEGIN IMMEDIATE")
        removed_pending = _prune_pending(connection, now)
        lock_descriptor = _acquire_lock(directory)
        removed_running = 0
        if lock_descriptor is not None:
            rows = connection.execute(
                "SELECT id, pid FROM queue WHERE state = 'running'"
            ).fetchall()
            for row in rows:
                if _pid_alive(row["pid"]):
                    continue
                connection.execute("DELETE FROM queue WHERE id = ?", (row["id"],))
                removed_running += 1
        connection.execute("COMMIT")
    except Exception:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        _release_lock(lock_descriptor)
        connection.close()
    return {
        "removed_pending": int(removed_pending),
        "removed_running": int(removed_running),
    }


def _run_cli(argv):
    if "--" not in argv:
        raise QueueError("run requires -- COMMAND [ARGS...]")
    separator = argv.index("--")
    option_args = argv[:separator]
    command = argv[separator + 1 :]
    parser = argparse.ArgumentParser(prog="queue.py run")
    parser.add_argument("--key", required=True)
    parser.add_argument("--priority", type=int, choices=(0, 1), default=None)
    parser.add_argument("--max-wait", type=int, default=None)
    parser.add_argument("--ttl", type=int, default=None)
    try:
        args = parser.parse_args(option_args)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    validate_key(args.key)
    priority = default_priority() if args.priority is None else args.priority
    max_wait = (
        default_max_wait()
        if args.max_wait is None
        else validate_positive(args.max_wait, "--max-wait")
    )
    ttl = (
        default_ttl()
        if args.ttl is None
        else validate_positive(args.ttl, "--ttl")
    )
    return run_job(args.key, priority, max_wait, ttl, command)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("queue: command is required", file=sys.stderr)
        return 2
    command = args[0]
    try:
        if command == "run":
            return _run_cli(args[1:])
        if command == "status":
            parser = argparse.ArgumentParser(prog="queue.py status")
            parser.add_argument("--json", action="store_true")
            try:
                parsed = parser.parse_args(args[1:])
            except SystemExit as exc:
                return int(exc.code) if isinstance(exc.code, int) else 2
            snapshot = status_snapshot()
            if parsed.json:
                print(json.dumps(snapshot, sort_keys=True))
            else:
                print(
                    "pending=%d running=%d max_pending=%d"
                    % (
                        snapshot["pending"],
                        snapshot["running"],
                        snapshot["max_pending"],
                    )
                )
            return 0
        if command == "clear-stale":
            if len(args) > 1:
                raise QueueError("clear-stale takes no arguments")
            result = clear_stale()
            print(json.dumps(result, sort_keys=True))
            return 0
        if command == "record-skip":
            parser = argparse.ArgumentParser(prog="queue.py record-skip")
            parser.add_argument("--key", required=True)
            parser.add_argument("--reason", required=True)
            try:
                parsed = parser.parse_args(args[1:])
            except SystemExit as exc:
                return int(exc.code) if isinstance(exc.code, int) else 2
            record_skip(parsed.reason, key=parsed.key)
            return 0
        raise QueueError("unknown command")
    except QueueError as exc:
        print("queue: " + str(exc), file=sys.stderr)
        return 2
    except sqlite3.Error:
        print("queue: queue database is unavailable", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
