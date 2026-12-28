# PR Cap Labels and Pre-Model Skip Plan

## Issue

#45 — Gate passive PR agents by repo label cap before any model call.

## Goal

When a repository already has the maximum allowed open bot pull requests,
every passive PR bot for that repository skips before cloning or calling the
model, exits cleanly, and moves its rotation cursor onward. Bot PRs carry
labels so the cap works even if the shared GitHub App is used for other work,
and a repo-wide cap prevents several roles from each filling their own cap.

## Assessment findings

- `ensure_pr_cap` counts open PRs per role using head branch prefix
  `bot/<role>/` and runs before scratch clone/model; that ordering is good.
- It raises `BotRefusal` (exit 2), which Hermes reports as a job error instead
  of a quiet skip, and it does not advance rotation, so a capped current repo
  can keep refusing every pass.
- PRs are not labeled. Only per-role cap exists: seven roles x three PRs can
  mean up to 21 open bot PRs in one repo. There is no repo-wide cap.
- `publish_pull_request` rechecks the cap after verification and checks
  existing remote branch only after verification, so duplicate work can spend
  check time and model tokens before being dropped.
- The global queue (#44) removes ordinary overlap, but a publish-time cap
  recheck is still required for direct/manual runs or a schedule race.

## Cap policy

- Label every bot PR with `pr-bot` and role label `pr-bot:<role>` (for
  example `pr-bot:code-cleaner`).
- Count an open PR toward a role/repo when either:
  - it has `pr-bot` (and `pr-bot:<role>` for the role count) in its labels, or
  - its head branch starts with `bot/<role>/` (keeps pre-label PRs counted and
    survives a label API issue).
- Default caps:
  - Repository-wide open bot PRs: **3** across all roles.
  - Per-role open bot PRs per repository: **3** (existing contract, subject to
    the repo-wide cap).
  - Optional site fields `max_open_prs` and `max_open_prs_per_role` override
    each cap per repository after validation (defaults 3/3; sensible range
    1–20).
- At any cap: quiet `SKIP_CAP` exit 0, no clone, no model call, no failure
  record, no room error; advance rotation so other repos are still scanned.
- Recheck cap at publish time before push/create; check remote branch exists
  after the model decision is validated but before applying/verifying when
  possible; if branch exists, skip quietly without running verification.

## Deliverables

1. **01-label-cap-gating.md** — labels, label-or-branch counting, repo-wide
   and per-role caps, site schema, publish label creation/application, docs,
   and tests.
2. **02-pre-model-skip-dedupe.md** — quiet pre-model cap skip, rotation
   advancement, publish-time recheck, branch-exists ordering, state behavior,
   and tests.

## Related guidance

Update `podverse/org-shared` `llm/skills/org-pr-bots/SKILL.md` in the same
rollout (separate PR into org-shared `main`) so the org skill's throttling
section matches the repo-wide cap and labels. Do not commit org-shared plan
state in `podverse/bots`.

## Handoff

- **Done:** Assessment captured; label/cap policy and skip behavior planned.
  Phases 01 and 02 were implemented and merged via PR #51 into `main`
  (`feature/pr-bot-cap-labels`). The model-policy guard work (#43) merged via
  PRs #52 and #54, and the passive queue/token budgets plan (#44) merged via
  PR #53. PR #46 remains the draft plan-only record and was not merged.
- **Next agent work:** The `podverse/org-shared`
  `llm/skills/org-pr-bots/SKILL.md` throttling follow-up from #51 is still
  **open**. Remote org-shared `main` still says "At most 3 open PRs per bot per
  repository" and does not mention the repo-wide cap, `pr-bot` /
  `pr-bot:<role>` labels, or quiet cap and existing-branch skips. Update it in a
  separate PR into org-shared `main`. PR-bot scheduling remains gated by #42
  room/credential setup; #43 and #44 are merged.
- **Operator decisions:** The repo-wide default cap of 3 open bot PRs per
  repository and per-role default of 3 are implemented and merged; site entries
  can override both per repo. Confirm if different repository defaults are
  wanted.
- **Operator actions:** Ensure the shared GitHub App has Issues write so it can
  create/apply labels; confirm labels `pr-bot` and `pr-bot:<role>` are created
  by onboarding or let the publish layer create them. Remove merged worktrees
  `podverse-bots_feature_pr_bot_cap_labels` and
  `podverse-bots_feature_passive_bot_queue` when no longer needed. PR #46 can be
  closed by the operator if no further plan edits are needed.
- **Open questions and blockers:** The org-shared skill wording update remains
  open (separate PR); PR-bot scheduling still depends on #42.
