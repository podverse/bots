# Passive bot queue and token budgets

Scheduled passive model-calling jobs share one single-flight queue on the computer
that runs the bots. Only one scheduled passive job runs at a time across every
profile. A job that cannot start within its bounded wait exits quietly with code 0
and tries again on a later schedule. Queue state stays on the operator's computer,
never in this repository or a profile checkout.

## Scope

Queued jobs:

- The 16 passive PR-bot profiles: `podverse-<role>` and `metaboost-<role>` for
  `code-cleaner`, `security-scanner`, `guidance-auditor`, `docs-sync`,
  `ci-optimizer`, `dep-hygiene`, `test-gaps`, and `architecture-drift`.
- `podverse-triage` and `metaboost-triage`.
- `podverse-ci-triage`.

Not queued:

- `podverse-user-testing` runs once a day at a fixed time (`0 16 * * *` UTC) and
  its summary uses no model.
- Interactive Matrix rooms are not queue jobs.

## State and lock

The queue uses a stdlib-only SQLite database and one advisory OS file lock:

- State directory: `PASSIVE_QUEUE_DIR` or `~/.hermes/passive-queue`, mode `700`.
- Database: `queue.sqlite3`, mode `600`, WAL mode with a busy timeout.
- Lock: `queue.lock`, mode `600`. The running job holds an exclusive `flock` for
  its whole run.

Tables:

- `queue`: one row per pending or running job (`id`, `key`, `priority` 0 or 1,
  `state` `pending`/`running`, `pid`, `enqueued_at`, `started_at`, `expires_at`).
  A unique partial index allows only one active row per key.
- `skips`: bounded latest 200 audit rows (`at`, `reason`, `key`, optional
  `duration_ms`, `exit_code`). Reasons are safe tokens such as `completed`,
  `coalesced`, `queue-full`, `queue-timeout`, `expired`, `interrupted`,
  `no-candidates`, `usage-weekly`, or `budget-hour`. Never command arguments,
  environment values, output, or secrets.
- `model_calls`: `id`, `profile`, `role`, `called_at`, `outcome` for the shared
  local model-call budget.

Queue rules:

1. **Global single-flight:** only the process holding `queue.lock` may run a
   command, across every included profile.
2. **Bounded wait:** triage and CI triage wait at most 120 s by default; PR bots
   wait at most 300 s. A timeout removes the job's pending row, records a safe skip,
   prints nothing, and exits 0.
3. **Bounded backlog:** pending depth defaults to 8. A duplicate pending/running
   key coalesces; a full queue rejects a new pending entry. Expired pending rows
   are removed. Completed, failed, and skipped entries never stay in `queue`.
4. **Fair priority:** priority 0 is alpha triage and CI triage; priority 1 is PR
   bots. Within a priority, jobs start in enqueue order (`id`).
5. **Stale recovery:** a `running` row with a dead PID is reclaimed only after the
   queue acquires the global lock. A live holder is never cleared. A leftover lock
   file without a live holder is harmless because the OS releases `flock` when the
   process exits; the next job recovers the dead row automatically.
6. **Quiet skip:** queue-full, coalesced, queue-timeout, expiry, usage ceiling, and
   budget ceiling all exit 0 without an error notice. A command that actually runs
   returns its own exit code, including nonzero failures.

The child environment receives `PASSIVE_QUEUE_ACTIVE=1`,
`PASSIVE_QUEUE_KEY=<key>`, and `PASSIVE_QUEUE_DIR=<state dir>`. The wrapper also
sets `PASSIVE_QUEUE_SCRIPT` for the child when it was not already set.

## CLI

```bash
python3 ~/.hermes/passive-queue/queue.py run \
  --key podverse-triage --priority 0 --max-wait 120 --ttl 7200 -- \
  python3 /path/to/job-script.py [original arguments...]

python3 ~/.hermes/passive-queue/queue.py status --json
python3 ~/.hermes/passive-queue/queue.py clear-stale
```

`status --json` reports only safe counts and recent audit fields: `pending`,
`running`, `max_pending`, `oldest_pending_age_seconds`,
`oldest_running_age_seconds`, and up to ten recent `skips` entries. It never
prints commands, environment values, or secrets.

`clear-stale` is an optional diagnostic. It removes expired pending rows and
running rows whose PID is dead while the queue lock is free. It never clears a
live pending or running job.

Environment defaults (validated as positive integers; priority must be 0 or 1):

- `PASSIVE_QUEUE_MAX_PENDING=8`
- `PASSIVE_QUEUE_MAX_WAIT_SECONDS=300`
- `PASSIVE_QUEUE_JOB_TTL_SECONDS=7200`
- `PASSIVE_QUEUE_PRIORITY=1`
- `PASSIVE_QUEUE_DIR` — optional state directory override
- `PASSIVE_QUEUE_SCRIPT` — path to this installed `queue.py` in each included
  profile `.env`; path only, never queue values or credentials
- `PASSIVE_QUEUE_ACTIVE=1` — set by the queue wrapper in the child environment
- `PASSIVE_QUEUE_BYPASS=1` — explicit local unit-test bypass only; never set it in
  a production profile

## Script integration

`pr_bot_run.py`, `triage-digest.py`, and `test-triage-sweep.py` re-exec themselves
through `queue.py run` using `sys.executable` and their original arguments, so
cron lines stay unchanged:

| Script | Queue key | Priority | Max wait |
| --- | --- | --- | --- |
| `triage-digest.py` (Podverse profile) | `podverse-triage` | 0 | 120 s |
| `triage-digest.py` (MetaBoost profile) | `metaboost-triage` | 0 | 120 s |
| `test-triage-sweep.py` | `podverse-ci-triage` | 0 | 120 s |
| `pr_bot_run.py` | `podverse-<role>` / `metaboost-<role>` | 1 | 300 s |

Dry-run modes do not touch queue state and do not call the model. In production a
missing or non-executable `PASSIVE_QUEUE_SCRIPT` fails closed with a safe setup
error before any clone or model call. Unit tests use the explicit local bypass or
an injected queue helper; repository tests never require the operator queue.

## Token budgets and pre-model checks

Before a PR-bot clone or model request, and before a triage/CI-triage model
request, the entry scripts check the OpenCode Go usage ceilings and the local
model-call budget.

- **Go usage ceiling:** `GET https://opencode.ai/inference/go/v1/usage` with the
  explicit user agent `podverse-bots/1.0 (https://github.com/podverse/bots)` and a
  bearer token read from `OPENCODE_GO_API_KEY` (environment or profile `.env`,
  never printed). Default ceilings: rolling < 50%, weekly < 75%, monthly < 85%.
  Overrides are `BOT_USAGE_MAX_ROLLING_PERCENT`,
  `BOT_USAGE_MAX_WEEKLY_PERCENT`, and `BOT_USAGE_MAX_MONTHLY_PERCENT`, validated
  1–100. A failed request, malformed response, non-`ok` status, missing data, or
  percent at/above its ceiling blocks without retry and returns exit 0 quietly
  with a safe audit reason such as `usage-weekly`.
- **Local call budget:** the queue database's `model_calls` table allows at most
  4 provider attempts per hour and 40 per day across all passive profiles by
  default. Overrides are `PASSIVE_MAX_MODEL_CALLS_PER_HOUR` and
  `PASSIVE_MAX_MODEL_CALLS_PER_DAY`. A reservation is written atomically before
  the provider call; deterministic skips and no-candidate passes do not consume
  budget. A failed provider attempt after reservation counts; a blocked call does
  not. Exhausted budget records `budget-hour` or `budget-day` and exits 0 quietly.

The PR-bot state file also records a safe `last_skip` object with `at`, `repo`,
`role`, and `reason`; skip reasons never contain secrets. The model policy and
usage check run before the model request even when the job is wrapped by the
queue. Keep OpenCode Go **Extra Usage / Use balance** off and provider fallbacks
empty so a limit blocks instead of billing.

## Operator installation

Operator actions, not repository commits:

1. Copy `scripts/passive-queue/queue.py` to
   `~/.hermes/passive-queue/queue.py` (mode 600 or executable as preferred).
   Also copy `scripts/model-policy/model_policy.py` beside the profile job
   scripts, or set `MODEL_POLICY_SCRIPT` to its installed path, and install the
   changed job scripts.
2. In each included profile's `.env`, add only the path pointer:
   `PASSIVE_QUEUE_SCRIPT=~/.hermes/passive-queue/queue.py` (expanded to the
   operator's real path). Do not put queue state in the repository or profile
   checkout.
3. Convert the existing Podverse triage, MetaBoost triage, and Podverse CI triage
   Hermes cron scripts to invoke the updated scripts (queue mode is automatic)
   while keeping the existing `*/30 * * * *` schedules and priority 0.
4. Verify single-flight with a fake slow command:

   ```bash
   mkdir -p "$HOME/.hermes/passive-queue"
   # Terminal 1 (slow holder):
   python3 ~/.hermes/passive-queue/queue.py run --key verify-a --priority 1 \
     --max-wait 30 -- python3 -c "import time; time.sleep(10)"

   # Terminal 2 (must wait, then run after terminal 1):
   python3 ~/.hermes/passive-queue/queue.py run --key verify-b --priority 1 \
     --max-wait 15 -- python3 -c "print('second job ran')"

   # Terminal 3/4 while terminal 1 is still running (must exit 0 with no output
   # when full or timed out):
   PASSIVE_QUEUE_MAX_PENDING=1 python3 ~/.hermes/passive-queue/queue.py run \
     --key verify-c --priority 1 --max-wait 1 -- python3 -c "print('must not run')"
   python3 ~/.hermes/passive-queue/queue.py status --json
   ```

   Confirm only one child runs at a time, the full/timeout wrapper exits 0 with no
   output, and `status --json` shows safe counts and a recent skip audit reason.
5. Add PR-bot schedules only after #42 (room/credentials), #43 (model guard), and
   #45 (PR cap labels) are complete. Start with `podverse-code-cleaner` and
   `podverse-docs-sync` only, every 4 hours at staggered minute offsets; observe
   queue and usage for 48 hours before enabling another role. Proposed final
   offsets are distinct minutes per PR role every 4 hours, with MetaBoost offset
   +2 minutes from its Podverse counterpart.
6. Pause PR-bot schedules immediately if waits exceed 300 s, the queue fills, or
   usage ceilings trigger repeatedly.

## Recovery and troubleshooting

- `queue.py status --json` shows pending/running counts, oldest ages, and recent
  skip reasons. Never include command output or secrets in status.
- If a pending job waits too long, its wrapper times out quietly and deletes its
  row. Check recent skips for `queue-timeout` or `expired`.
- If a holder was killed, the next queued job checks the dead PID and reclaims the
  stale running row only after acquiring `queue.lock`. `queue.py clear-stale` is
  available as a manual diagnostic, but never kills or clears a live job. Do not
  delete `queue.sqlite3` or `queue.lock` while a live job is running.
- If a setup error appears in logs, verify `PASSIVE_QUEUE_SCRIPT` exists and
  `MODEL_POLICY_SCRIPT` points to the installed `model_policy.py`. Queue skips,
  usage ceilings, and budget ceilings are local quiet skips, not Hermes errors or
  room notices.

## Tests

```bash
python3 scripts/passive-queue/test_queue.py
python3 scripts/model-policy/test_model_policy.py
python3 scripts/pr-bots/test_pr_bot_run.py
python3 scripts/test_triage_digest.py
python3 scripts/test_test_triage_sweep.py
bash scripts/check-public.sh
git diff --check
```
