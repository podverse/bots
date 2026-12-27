# Shared PR-Bot Execution & Publish Harness Plan

## Goal

Build the reusable, deterministic execution and publish layer in `podverse/bots` that powers all passive PR-authoring maintenance bots (`code-cleaner`, `security-scanner`, `guidance-auditor`, `docs-sync`, `ci-optimizer`, `dep-hygiene`, `test-gaps`).

## Core Architecture & Safety Invariants

1. **Model & runtime**
   - Uses **DeepSeek V4.1 Flash 1214** (`opencode-go/deepseek-v4.1-flash`) via Hermes Agent.
   - Strictly adheres to `hermes-one-job`: one Hermes profile, one Element room, and one job directory per role and Element space.
   - **Space routing:**
     - **MetaBoost bots** space (`metaboost-<role>` profiles): `podverse/metaboost`, `podverse/metaboost-registry`, `v4v-io/metaboost-registry`, `v4v-io/metaboost.cc`.
     - **Podverse bots** space (`podverse-<role>` profiles): `podverse/podverse`, `podverse/org-shared`, `podverse/bots`, `podverse/partytime`, `podverse/renovate-config`, `podverse/k.podcastdj.com`, `podverse/pv-nixos-flake`, `v4v-io/v4v.io`.

2. **Isolation from read-only triage checkouts**
   - Every PR-bot run clones or resets an **isolated scratch worktree** outside `podverse/bots` (e.g., `~/.hermes/jobs/<profile>/scratch/<repo>`).
   - Never edits or touches the read-only checkouts used by triage bots.
   - Scratch directories are cleaned after each run.

3. **Least-privilege GitHub App & secret boundary**
   - Model never holds the GitHub App private key, never mints tokens, and never runs `git push` or `gh`.
   - Separate GitHub App per space (or per role) with minimum permissions: `Contents: read/write`, `Pull requests: read/write`, `Issues: read/write`, `Metadata: read`.
   - Deterministic scripts mint short-lived `ghs_` installation tokens from OpenBao-backed credentials (`secret/bots/air`), refusing personal tokens.
   - Protected branches (`main`, `develop`, `staging`, and repo default branches) remain locked by GitHub Rulesets; bots only push `bot/<role>/<slug>` branches and never merge.

4. **Deterministic verification gate (mandatory before any PR)**
   - Before pushing a branch or opening a PR, the harness runs the target repo's configured verification commands (lint, type-check, targeted unit tests, and `check-public.sh` / redaction scan).
   - If any check fails, the run aborts cleanly, discards the scratch branch, records the failure in local state, and opens **no PR**.

5. **Confidence routing & PR posture**
   - **Ready-for-review PRs only:** Bots never open draft PRs.
   - **High confidence + all checks pass + within cap:** Push `bot/<role>/<slug>` and open a ready-for-review PR with a clear explanation of *why* the change improves readability/DRY/safety and what checks passed.
   - **Medium confidence / uncertain operator preference:** Open a **deduped GitHub Issue** with context, proposed options, and explicit open questions for the operator.
   - **Sensitive security finding on a public repo:** Never open a public PR or public issue; append to `private-findings.md` and send a redacted alert to Element.

6. **Throttling, rotation, and deduplication**
   - **Open PR cap:** Maximum **3 open PRs per bot per repository** (checked via GitHub API before scanning/publishing).
   - **Repo rotation cursor:** State file (`state.json` outside repo) tracks last-scanned repo, directory slice, and fingerprint cooldowns so bots sweep all nextgen repos smoothly throughout the day without repeatedly targeting the same files.
   - **Path guardrails:** Configurable denylist per repo (e.g., `.env*`, SOPS/secrets, SQL migrations, lockfiles unless explicitly allowed by `dep-hygiene`).

## Repository & Doc Updates Planned

1. Update `AGENTS.md` and `README.md` in `podverse/bots` to document the distinction between **read-only triage/observer bots** and **scoped PR-authoring maintenance bots** (updating the blanket read-only wording while preserving read-only guarantees for triage checkouts and bot-repo checkouts).
2. Add `docs/pr-bot-harness.md` and `docs/pr-bot-site.example.json` (showing the nextgen repo inventory, default branches, check commands, public/private flags, space routing, and forward-thinking instructions for enrolling new nextgen repos).
3. Add shared scripts under `scripts/pr-bots/`:
   - `pr_bot_common.py` — site/state validation, OpenBao/App JWT & `ghs_` token minting, open-PR cap check (max 3), redaction & secret-pattern scanner, repo/slice rotation.
   - `pr_bot_run.py` — scratch clone/worktree setup, bounded file context extraction, DeepSeek V4.1 Flash 1214 invocation, patch application, deterministic verification gate, and decision dispatch.
   - `publish_pr.py` — pushes `bot/<role>/<slug>` via `ghs_` token and creates a **ready-for-review** PR (never draft) with structured body.
   - `publish_issue.py` — opens or comments on a deduped GitHub Issue for uncertain findings / open operator questions.
   - Unit tests (`test_pr_bot_common.py`, `test_pr_bot_run.py`, `test_publish_pr.py`, `test_publish_issue.py`).

## Rollout Order

1. Finalize org-wide governance (`podverse/org-shared` PR #165).
2. Implement and test this shared harness (`pr-bot-harness`) with `--dry-run` mode verified against `podverse/podverse` and `podverse/metaboost`.
3. Provision GitHub App(s), OpenBao keys (`secret/bots/air`), and Element rooms.
4. Enable individual bot roles incrementally, starting with `code-cleaner` and `docs-sync`.
