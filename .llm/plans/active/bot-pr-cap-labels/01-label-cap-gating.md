# 01 — Label-Based PR Cap and Site Caps

**Model:** DeepSeek V4.1 Flash 1214 · **Reasoning:** high

Add bot PR labels, count open bot PRs by label or branch prefix, and enforce a
repo-wide cap alongside the existing per-role cap.

## Files

- Update: `scripts/pr-bots/pr_bot_common.py`,
  `scripts/pr-bots/test_pr_bot_common.py`
- Update: `scripts/pr-bots/publish_pr.py`,
  `scripts/pr-bots/test_publish_pr.py`
- Update: `scripts/pr-bots/publish_issue.py` only if a shared label helper is
  reused; do not change issue fingerprint behavior.
- Update: `docs/pr-bot-harness.md`, `docs/pr-bot-site.example.json`,
  `docs/code-cleaner.md`, `docs/security-scanner.md`,
  `docs/guidance-auditor.md`, `docs/docs-sync.md`, `docs/ci-optimizer.md`,
  `docs/dep-hygiene.md`, `docs/test-gaps.md`, `AGENTS.md`, `README.md` where
  cap/label behavior is stated.

## Constants and counting

1. In `pr_bot_common.py`:
   - `PR_BOT_LABEL = "pr-bot"`.
   - `PR_BOT_ROLE_LABEL_PREFIX = "pr-bot:"`.
   - `OPEN_PR_CAP_PER_REPO = 3`, `OPEN_PR_CAP_PER_ROLE = 3` (keep `OPEN_PR_CAP`
     alias if existing callers/tests import it).
   - `pr_bot_labels(role)` returns `["pr-bot", "pr-bot:" + role]` after role
     validation.
2. Replace `open_bot_pr_count` internals with a safe helper that pages through
   open PRs (`state=open&per_page=100&page=N`) and returns tuple/list records
   with number, head ref, and label names. Match:
   - role count: label `pr-bot:<role>` OR head ref starts `bot/<role>/`;
   - repo total: label `pr-bot` OR any head ref starts `bot/` matching a
     validated bot role branch.
   - Ignore non-bot PRs even if the app authored them.
3. Add `check_pr_caps(repo, role, token, repo_cap, role_cap, api_url=...)`
   returning `{"ok": bool, "reason": "repo-cap"|"role-cap"|"", "repo_open":
   int, "role_open": int}`. Keep a raising wrapper only where a caller needs
   fail-closed behavior; use the non-raising check for pre-model skip.
4. Extend `validate_site` repo entry with optional integer fields
   `max_open_prs` and `max_open_prs_per_role`. Reject booleans, non-integers,
   and values outside 1–20; default both to 3. Include them in the cleaned
   site entry and preserve omitted defaults in docs examples.
5. Tests cover label match, branch-prefix fallback, union dedupe (same PR
   counted once), unrelated app-authored PR ignored, pagination, role vs repo
   caps, and site validation edge cases.

## Label creation and application

6. In `publish_pr.py`:
   - Before pushing/creating a PR, ensure both labels exist for the repo using
     the installation token:
     - list/check existing labels (`GET /repos/<repo>/labels?per_page=100`);
     - create missing label via `POST /repos/<repo>/labels` with safe color,
       description, and name;
     - handle an already-exists race by re-reading; fail closed before push if
       labels cannot be ensured.
   - After `create_ready_pr` returns the PR number, apply labels via
     `POST /repos/<repo>/issues/<number>/labels` with
     `{"labels": ["pr-bot", "pr-bot:<role>"]}`. Never print token or raw API
     error bodies.
   - `create_ready_pr` remains the PR creation call; keep existing redaction
     and body composition. If label application fails after PR creation,
     return/raise a safe operator-visible error containing only the PR URL and
     reason; branch-prefix counting still protects the cap.
   - Add tests with mocked GitHub API for label existence, label creation,
     label application, idempotent existing labels, label API failure before
     push, and safe error output.
7. Document onboarding: every repo using PR bots needs the labels (auto-created
   by the publish layer as a convenience; document manual creation too) and the
   shared App keeps Issues write; label names are public and contain no
   machine or secret data.

## Verification

```bash
python3 scripts/pr-bots/test_pr_bot_common.py
python3 scripts/pr-bots/test_publish_pr.py
python3 scripts/pr-bots/test_publish_issue.py
bash scripts/check-public.sh
git diff --check
```
