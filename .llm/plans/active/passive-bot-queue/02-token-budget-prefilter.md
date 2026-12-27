# 02 — Token Budgets, Deterministic Prefilter, and Context Caps

**Model:** DeepSeek V4.1 Flash 1214 · **Reasoning:** high

Stop spending provider tokens on passes that have no candidate evidence, cap
each prompt and backlog, and enforce global usage/model-call ceilings before
every model request.

## Files

- Update: `scripts/pr-bots/pr_bot_run.py`,
  `scripts/pr-bots/pr_bot_common.py`, role modules under
  `scripts/pr-bots/roles/` as needed, and their tests.
- Update: `scripts/triage-digest.py`, `scripts/test_triage_digest.py`.
- Update: `scripts/test-triage-sweep.py`, `scripts/test_test_triage_sweep.py`.
- New/updated: `scripts/model-policy/model_policy.py` budget/usage helpers
  (coordinate with plan 01/model policy work; import path must work from
  profile install directories or be passed in tests).
- Update: `docs/pr-bot-harness.md`, `docs/triage.md`, `docs/test-triage.md`,
  `docs/passive-queue.md`, role docs if caps/context change operator-visible
  behavior.

## Deterministic pre-model gate

1. In `pr_bot_run.py`, after cloning and listing allowed files, before
   `extract_context` / `query_model`:
   - Call an optional role hook `prefilter(repo_dir, files)` (or
     `select_evidence(repo_dir, files)`) that returns candidate paths and
     bounded evidence.
   - If the result is empty, advance rotation, save state with a safe
     `last_skip`/skip reason (`no-candidates`), clean scratch, and return
     `SKIP_NO_CANDIDATES` with exit 0. Never call the model.
   - Extract context only from candidate paths, not every allowed path in the
     slice.
2. Role hooks:
   - `docs-sync`: use existing `check_markdown_links`, env example/config key
     diff evidence, and `openapi_route_diff`; return only files with findings.
   - `guidance-auditor`: use `check_stale_references`,
     `check_skill_frontmatter`, and broken-symlink findings.
   - `ci-optimizer`: use `scan_repository` / `scan_text` / protected-path rules;
     return only files with findings.
   - `security-scanner`: use `select_candidates` plus deterministic workflow
     hardening / unpinned-action checks to return flagged files.
   - `dep-hygiene`: use `detect_org_shared_lag`, `find_unused_dependencies`,
     `tier_violations`, and workspace checks as evidence.
   - `test-gaps`: use `select_candidates` with available recent/coverage data;
     if no history exists, bound to at most 3 candidate files per pass.
   - `code-cleaner`: no deterministic detector exists; bound to at most 3
     candidate files per pass (small rotation) and skip empty slices.
3. Shrink context constants:
   - `MAX_CONTEXT_FILE_BYTES`: 20000 → 8000.
   - `MAX_CONTEXT_TOTAL_BYTES`: 120000 → 32000 (or smaller if evidence
     snippets stay under it).
   - `DEFAULT_SLICE_SIZE`: keep rotation workable but make candidate limits
     per role explicit; never send more than the total byte cap.
   - Add tests using a fake large file asserting truncation and total bytes
     <= 32000 and that evidence-only extraction excludes non-candidate files.

## Batch and cap model calls

4. **Triage priority batching** (`triage-digest.py`):
   - Replace per-alert `choose_priority` loop with one model call per digest
     for up to five new alert names/namespaces, using the triage-specific
     model policy (`hy4-flash`, `none`).
   - Prompt asks for one safe token per alert line (or a strict JSON map);
     parse defensively, enforce the `ArgoAppDegraded` never-low rule, and fall
     back to `priority:medium` on invalid/empty output.
   - Keep zero calls when there are no new firing alerts; update tests to
     assert one call for multiple alerts and safe fallback.
5. **CI triage pending cap** (`test-triage-sweep.py`):
   - Set default `TEST_TRIAGE_MAX_ITEMS=20` (validated 1–100); keep env override
     documented. Process oldest items first; pending items stay in state for
     later sweeps.
   - Assert no model call when digest has no pending items and that a large
     digest sends at most the cap.
6. **Local model-call budget + Go usage** (`model_policy.py` / queue DB):
   - Before each model call, atomically check queue `model_calls` counts:
     default max 4 calls/hour and 40 calls/day across all passive profiles
     (`PASSIVE_MAX_MODEL_CALLS_PER_HOUR`, `PASSIVE_MAX_MODEL_CALLS_PER_DAY`).
     Count only actual provider attempts; deterministic skips/no-candidates do
     not consume budget. Record an outcome row before/with the call and remove
     or mark failed if the process crashes.
   - Before clone/model, run Go usage ceiling check from plan 01
     (`rolling < 50%`, `weekly < 75%`, `monthly < 85%`; env overrides). Fail
     closed on endpoint error/status not ok; record safe `last_skip`/audit
     reason and return exit 0 with no model call. Do not retry in a loop.
   - Verify model policy and usage checks run before model call even when the
     queue is used; no secret values in skip reasons, state, or queue DB.
   - Tests with mocked usage/counters: under limit allowed; hour/day limit and
     each usage threshold block; endpoint error blocks; failed/blocked call
     increments only actual attempts as specified.

## Verification

```bash
python3 scripts/model-policy/test_model_policy.py
python3 scripts/passive-queue/test_queue.py
python3 scripts/pr-bots/test_pr_bot_run.py
python3 scripts/pr-bots/test_pr_bot_common.py
python3 scripts/pr-bots/test_code_cleaner.py
python3 scripts/pr-bots/test_docs_sync.py
python3 scripts/pr-bots/test_security_scanner.py
python3 scripts/pr-bots/test_guidance_auditor.py
python3 scripts/pr-bots/test_ci_optimizer.py
python3 scripts/pr-bots/test_dep_hygiene.py
python3 scripts/pr-bots/test_test_gaps.py
python3 scripts/test_triage_digest.py
python3 scripts/test_test_triage_sweep.py
bash scripts/check-public.sh
git diff --check
```
