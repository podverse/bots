# 02 — Pre-Model Cap Skip, Rotation, and Duplicate Branch Ordering

**Model:** DeepSeek V4.1 Flash 1214 · **Reasoning:** high

Make cap hits quiet, non-error skips before clone/model, keep rotation moving,
and avoid running verification for work that is already capped or already has
a remote bot branch.

## Files

- Update: `scripts/pr-bots/pr_bot_run.py`,
  `scripts/pr-bots/test_pr_bot_run.py`
- Update: `scripts/pr-bots/publish_pr.py`,
  `scripts/pr-bots/test_publish_pr.py`
- Update: `scripts/pr-bots/pr_bot_common.py`,
  `scripts/pr-bots/test_pr_bot_common.py`
- Update: docs in `docs/pr-bot-harness.md` and role docs that describe skip
  and rotation behavior.

## Entry-point ordering

1. In `run_once` (non-dry-run) order work so expensive work is skipped:
   - load site/state and choose repo/slice;
   - load App credentials/mint installation token (needed for cap check);
   - check repo-wide and per-role caps using `check_pr_caps`:
     - if at cap, advance repo rotation to the next repository (add a helper in
       `pr_bot_common.py` such as `advance_rotation_repo(site, state)` that
       increments `repo_index` mod repo count and resets `slice=0`), save state
       without recording `last_failure`, clean nothing (no clone), and return
       `{"status": "SKIP_CAP", "repo": ..., "role": ..., "reason":
       "repo-cap"|"role-cap", "repo_open": int, "role_open": int}`;
     - main prints this safe JSON and exits 0; no `REFUSED`/error notification.
   - model policy/usage preflight (from #43/#44) before clone/model, then
     scratch clone/prefilter/model as designed by those plans.
   - Ensure a cap skip never calls `load_role_plugin`, `prepare_scratch_clone`,
     `extract_context`, or `query_model`.
2. Add optional safe `last_skip` state field (normalized by
   `_normalize_state`) with `{at, repo, role, reason}`; cap/branch/queue skips
   update it without touching `last_failure`. Keep existing state files valid
   and tests for normalization/save.
3. At publish time in `publish_pull_request`:
   - Before pushing/creating, call the same cap check (repo + role) with the
     repo site caps; if no longer ok, raise a dedicated non-error
     `BotCapReached` (subclass/explicit exception) or return a skip result so
     `run_once` maps it to `SKIP_CAP` exit 0, advances rotation, and records
     `last_skip` not `last_failure`.
   - Ensure no push, PR creation, or label mutation happens on cap refusal.
4. Branch-exists check ordering:
   - After validating a model `pr` decision (and before applying patch or
     running role validator/checks if possible), check whether
     `bot/<role>/<slug>` already exists remotely. Existing branch returns
     `SKIP_BRANCH_EXISTS` exit 0; advance rotation/save `last_skip`; do not run
     `apply_patch`, `run_verification_gate`, or push. Keep existing check in
     publish layer as defense in depth.
   - If branch existence check API/git operation fails, fail closed with a safe
     error as today; do not call model again.
5. Ensure `publish_pull_request` label creation/label application from plan 01
   still occurs for successful PRs, and successful publish/issue/private/skip
   behavior remains unchanged.

## Tests

- `run_once` with repo cap or role cap: `query_model`,
  `prepare_scratch_clone`, and role plugin loader are not called; result is
  `SKIP_CAP`; exit code 0; state rotation advanced to next repo; last_failure
  unchanged; last_skip set safely.
- `main` prints the safe skip JSON and not `REFUSED`; no secret values.
- Publish-time cap race: verification passes but cap check now fails before
  push/create; no push/PR mutation; run maps to quiet skip.
- Existing remote branch: no patch apply, verification, or push; safe skip
  result; branch check order asserted with mocks.
- Docs/tests assertions updated for repo-wide cap and labels from plan 01.

## Verification

```bash
python3 scripts/pr-bots/test_pr_bot_common.py
python3 scripts/pr-bots/test_pr_bot_run.py
python3 scripts/pr-bots/test_publish_pr.py
python3 scripts/pr-bots/test_publish_issue.py
bash scripts/check-public.sh
git diff --check
```
