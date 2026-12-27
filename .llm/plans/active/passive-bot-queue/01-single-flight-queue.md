# 01 — Single-Flight Passive Queue

**Model:** DeepSeek V4.1 Flash 1214 · **Reasoning:** max

Implement the cross-profile queue, global lock, bounded wait/backlog, and
wrapper used by all passive model-calling jobs.

## Files

- New: `scripts/passive-queue/queue.py` (stdlib only; no third-party deps)
- New: `scripts/passive-queue/test_queue.py`
- New: `docs/passive-queue.md`
- Update: `scripts/pr-bots/pr_bot_run.py`,
  `scripts/triage-digest.py`, `scripts/test-triage-sweep.py`
- Update: `docs/pr-bot-harness.md`, `docs/triage.md`, `docs/test-triage.md`,
  `README.md`, `docs/pr-bot-site.example.json` operator test list.
- Tests in `test_queue.py` are added to the docs test list and operator site
  check examples.

## Queue design

- State directory: `PASSIVE_QUEUE_DIR` or `~/.hermes/passive-queue`, mode 700;
  SQLite database `queue.sqlite3` mode 600 with WAL and `busy_timeout`.
- Tables:
  - `queue`: `id` autoincrement, `key` unique while pending/running, `priority`
    (0 or 1), `state` (`pending`/`running`), `pid`, `enqueued_at`,
    `started_at`, `expires_at`.
  - `model_calls`: `id`, `profile`, `role`, `called_at`, `outcome` for budget
    accounting in plan 02.
  - `skips`: bounded latest skip audit rows (reason, key, time), no secret
    values.
- CLI:
  - `queue.py run --key KEY --priority 0|1 --max-wait SECONDS --ttl SECONDS --
    COMMAND [ARGS...]`
  - `queue.py status --json` for safe counts (pending/running/oldest age).
  - `queue.py clear-stale` optional diagnostic; never clears live entries.
- Environment defaults (validated as positive integers):
  - `PASSIVE_QUEUE_MAX_PENDING=8`
  - `PASSIVE_QUEUE_MAX_WAIT_SECONDS=300`
  - `PASSIVE_QUEUE_JOB_TTL_SECONDS=7200`
  - `PASSIVE_QUEUE_PRIORITY=1`
  - `PASSIVE_QUEUE_SCRIPT` on job profiles pointing to the installed
    `queue.py`; `PASSIVE_QUEUE_ACTIVE=1` set only in the child environment.

## Run algorithm

1. Open/initialize the database with `BEGIN IMMEDIATE`.
2. Prune entries older than `expires_at`; reclaim a `running` row only when its
   PID is dead and the global lock file can be acquired.
3. If the same `key` is already pending or running, exit 0 silently (coalesce).
4. If pending count is at `max_pending`, record a skip and exit 0 silently.
5. Insert pending row with `expires_at = now + min(ttl, max_wait + run
   allowance)` and a monotonic sequence.
6. Poll (short sleep, e.g., 0.5–1 s) until:
   - own row is the first non-expired pending row by
     `(priority ASC, id ASC)` **and** the non-blocking `flock` on
     `queue.lock` succeeds (recheck head inside the lock), or
   - `max-wait` elapsed / row expired: delete own pending row, record skip,
     exit 0 silently.
7. Mark own row running, set PID/start, set `PASSIVE_QUEUE_ACTIVE=1` plus the
   key in the child env, run the command inheriting stdio, record duration and
   exit code in `skips`/status, delete the queue row in `finally`, release the
   lock. Return the command's exit code (except queue skips exit 0).
8. On SIGINT/SIGTERM remove a pending row or mark running interrupted; never
   leave the lock held.

## Script integration

- Add a tiny shared helper in each entry point (`pr_bot_run.py`,
  `triage-digest.py`, `test-triage-sweep.py`) that checks
  `PASSIVE_QUEUE_ACTIVE` and re-execs itself through `queue.py run` with:
  - key `podverse-triage` / `metaboost-triage` / `podverse-ci-triage`,
    priority 0, max-wait 120;
  - key `podverse-<role>` / `metaboost-<role>`, priority 1, max-wait 300.
- Preserve `--dry-run` without queue (dry-run must not touch queue state or
  call models). In production, if `PASSIVE_QUEUE_SCRIPT` is missing, fail
  closed with a safe setup-error exit unless explicitly bypassed for local
  tests.
- Use `sys.executable` and the original arguments so cron invocation stays
  unchanged; do not modify profile script paths or Hermes cron job `script`
  fields beyond what operator install docs require.
- Unit tests that invoke script mains set an injected queue helper or test the
  no-queue dry-run path; do not require the operator queue in repo tests.

## Operator installation documentation

- Install `queue.py` at `~/.hermes/passive-queue/queue.py` (copy from repo;
  no state in repo).
- In each included profile `.env`, add the queue script path variable only.
  Never store queue state in the repo or profile checkout.
- Verify with a fake slow command and two concurrent wrappers that only one
  runs at a time, and that a third/fourth exits 0 with a queue-full/timeout
  skip and no output noise.
- Document `queue.py status --json`, skip audit fields, log/room behavior, and
  recovery from leftover lock/PID entries.

## Tests

- Two concurrent processes: only one command runs; second starts after first
  exits.
- Duplicate key coalesces; pending max rejects extra with exit 0.
- Priority 0 starts before pending priority 1; FIFO within same priority.
- `max-wait`/TTL expiry removes own row and exits 0; no command runs.
- Killed holder with stale lock/PID is reclaimed safely.
- Child receives `PASSIVE_QUEUE_ACTIVE=1`; failure exit codes propagate for a
  command that actually ran (queue skip never returns nonzero).
- No secret values are written to SQLite or status output.

## Verification

```bash
python3 scripts/passive-queue/test_queue.py
python3 scripts/pr-bots/test_pr_bot_run.py
python3 scripts/test_triage_digest.py
python3 scripts/test_test_triage_sweep.py
bash scripts/check-public.sh
git diff --check
```
