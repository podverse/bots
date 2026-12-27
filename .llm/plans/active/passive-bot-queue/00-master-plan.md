# Single-Flight Passive Queue and Token Budget Plan

## Issue

#44 — Serialize passive bot runs with a bounded queue and usage budgets.

## Goal

Only one scheduled passive model-calling bot job runs at a time on a bot
machine, every job gets a fair bounded wait for its turn, and backlog, model
calls, context size, and OpenCode Go allowance cannot grow accidentally.

Scope of the queue:

- Included (passive, no fixed timeline): 14 PR-bot profiles (`podverse-*` and
  `metaboost-*` for the seven roles), `podverse-triage`, `metaboost-triage`,
  and `podverse-ci-triage`.
- Excluded: `podverse-user-testing` (fixed `0 16 * * *` UTC daily browser run,
  no model for its summary; it has timeline significance). Interactive Matrix
  rooms are not queue jobs.

## Assessment findings

- Each Hermes profile has its own cron scheduler and no shared lock. The three
  existing scheduled jobs (`podverse-triage`, `metaboost-triage`,
  `podverse-ci-triage`) all fire at `*/30 * * * *`; PR-bot schedules are not
  installed yet (#42).
- Observed OpenCode Go usage at assessment: rolling 5%, weekly **43%**,
  monthly 10%. Weekly headroom is already tight before PR bots start.
- `pr_bot_run.py` sends up to 25 files and 120,000 bytes of raw context to the
  model on every pass. Role deterministic helpers exist but are not used as a
  pre-model gate, so passes with no evidence still spend tokens.
- `triage-digest.py` makes up to five model calls per digest (one per new
  alert) for a one-token priority.
- `test-triage-sweep.py` has no default pending-item cap; a backlog is sent in
  one call unless an operator sets `TEST_TRIAGE_MAX_ITEMS`.
- There is no per-hour/day model-call budget and no check of the Go usage
  endpoint before provider requests.

## Queue invariants

1. **Global single-flight:** one OS lock per bot machine; concurrency is always
   1 across all included profiles. A stale lock from a dead PID is reclaimed
   only after verifying the process is gone.
2. **Bounded wait:** a scheduled job registers a queue entry and waits at most
   its `max-wait` (default triage/CI 120 s, PR bots 300 s). If it cannot start
   in time it deletes its pending entry, exits 0 quietly, and tries again on a
   later schedule.
3. **Bounded backlog:** coalesce by job key (no duplicate pending/running key),
   reject enqueue when pending depth is at the max (default 8), expire stale
   entries, and never retain failed/complete entries as a backlog.
4. **Fair priority:** priority 0 = alpha triage and CI triage; priority 1 =
   PR bots. Within a priority, FIFO by enqueue sequence; single-flight still
   applies across both priorities.
5. **Quiet skip is not a failure:** queue-full, queue-timeout, expiry, usage
   ceiling, and budget ceiling produce exit 0 and a safe local status, not a
   Hermes error or room notice.

## Token controls

- Deterministic pre-model candidate scan per role; no candidates means no
  model call.
- Reduce context caps from 120,000/20,000 bytes to 32,000/8,000 bytes total/file
  (or fewer for roles sending only evidence snippets).
- Batch triage priority into one model call per digest for up to five new
  alerts; keep the deterministic `priority:medium` fallback.
- Default CI test triage to at most 20 pending items per sweep.
- Enforce local model-call budgets (default 4 per hour and 40 per day across all
  passive jobs) and Go usage ceilings (rolling < 50%, weekly < 75%, monthly <
  85%, overriding model policy defaults only if both stay aligned).
- Keep Go Extra Usage/balance off and no provider fallbacks so limits block
  instead of billing.

## Deliverables

1. **01-single-flight-queue.md** — shared SQLite queue/wrapper, integration in
   the three job entry points, operator install, and contention tests.
2. **02-token-budget-prefilter.md** — deterministic prefilter hooks, context
   shrink, batched triage priority, CI pending cap, model-call/usage budgets,
   and tests.

## Rollout

1. Land the queue and budget code and run all listed unit tests + public check.
2. Install `scripts/passive-queue/queue.py` at `~/.hermes/passive-queue/queue.py`
   on the bot machine; configure the profile env pointer (path only, no
   values). Convert existing triage/CI cron jobs to use queue mode and verify
   two simultaneous manual triggers execute strictly one after the other.
3. Keep the existing triage/CI `*/30 * * * *` schedules (queued, priority 0).
4. Add PR-bot schedules only after #43 (model guard) and #45 (caps/labels)
   also land and #42 room/credential setup is complete. Start with
   `podverse-code-cleaner` and `podverse-docs-sync` only, every 4 hours with
   staggered minute offsets; observe usage/queue for 48 hours before enabling
   one more role. Final proposed offsets: PR roles every 4 hours at distinct
   minutes, MetaBoost offset +2 minutes from its Podverse counterpart.
5. Pause PR-bot schedules immediately if queue waits exceed 300 s, queue fills,
   or usage ceilings trigger repeatedly.

## Handoff

- **Done:** Assessment captured; queue invariants, budgets, and rollout plan
  written.
- **Next agent work:** Implement `01-single-flight-queue.md`, then
  `02-token-budget-prefilter.md`; follow `plan-completion` on merge.
- **Operator decisions:** Confirm local budget defaults (4/hour, 40/day) and
  Go usage thresholds before enabling schedules; they are env-configurable.
- **Operator actions:** Install queue on the bot machine; update existing three
  cron scripts jobs to queue mode; add PR-bot schedules only after #42/#43/#45.
- **Open questions and blockers:** PR-bot scheduling stays blocked by #42, #43,
  and #45; queue/budget code itself can start now.
