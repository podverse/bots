# 02 — Role Model Routing and Operator Rollout

**Model:** DeepSeek V4.1 Flash 1214 · **Reasoning:** high

Wire the model policy into every passive job script, pass explicit model,
provider, and reasoning to Hermes, and document the exact profile settings.

## Files

- Update: `scripts/pr-bots/pr_bot_common.py`, `scripts/pr-bots/pr_bot_run.py`,
  `scripts/pr-bots/test_pr_bot_common.py`,
  `scripts/pr-bots/test_pr_bot_run.py`
- Update: `scripts/triage-digest.py`, `scripts/test_triage_digest.py`
- Update: `scripts/test-triage-sweep.py`, `scripts/test_test_triage_sweep.py`
- Update: `docs/pr-bot-harness.md`, `docs/pr-bot-site.example.json`,
  `docs/code-cleaner.md`, `docs/security-scanner.md`,
  `docs/guidance-auditor.md`, `docs/docs-sync.md`, `docs/ci-optimizer.md`,
  `docs/dep-hygiene.md`, `docs/test-gaps.md`, `docs/triage.md`,
  `docs/test-triage.md`, `README.md`, `AGENTS.md` where model/cap facts live.
- Keep `docs/model-policy.md` from plan 01 as the single source for the policy
  table.

## Implementation steps

1. **PR-bot constants and validation** (`pr_bot_common.py`):
   - Replace the single `MODEL` constant with the policy default
     `opencode-go/deepseek-v4.1-flash` and a `ROLE_MODEL_POLICY` lookup for
     `code-cleaner`, `security-scanner`, `guidance-auditor`, `docs-sync`,
     `ci-optimizer`, `dep-hygiene`, and `test-gaps` using the master-plan
     table.
   - `validate_site` accepts only a model present in the approved policy; keep
     `model` optional and document that role reasoning is fixed by the policy.
   - Add a helper `role_model_policy(role)` and tests asserting every role has a
     model and supported reasoning.
2. **PR-bot invocation** (`pr_bot_run.py`):
   - Before cloning or calling the model, call the shared model preflight for
     the active profile and role. On refusal, return a safe `SKIP_MODEL`
     result (exit 0) and record only a safe reason in state; do not print env
     values.
   - Pass explicit `-m <model>`/`--provider opencode-go`/`--reasoning <level>`
     to `hermes chat` in `query_model`, using the policy values. Keep
     `--ignore-rules`, `--max-turns 1`, `--oneshot`, `--query-file`, and the
     existing bounded timeout.
   - Update tests to assert the exact model/provider/reasoning flags and that a
     policy refusal prevents `query_model` from being called.
3. **Alpha triage** (`triage-digest.py`):
   - Add a role key for the priority classifier using `hy4-flash` at `none`.
   - Before making the priority call, run the shared preflight; on refusal
     return an empty token so the existing draft path falls back safely
     without a provider request.
   - Pass explicit model/provider/reasoning flags to Hermes. Keep the existing
     40 second command timeout and safe token parsing; no alert/log text is
     added to the prompt.
   - Update tests with a fake policy preflight and fake Hermes runner.
4. **CI test triage** (`test-triage-sweep.py`):
   - Use `deepseek-v4.1-flash` at `high` for the sweep decision call; run
     preflight before `_query_model` and refuse safely if rejected.
   - Pass explicit model/provider/reasoning flags. Keep the existing behavior
     that no model is called when the digest has no pending items.
   - Update tests for flag construction and refusal before subprocess launch.
5. **Documentation and operator setup**:
   - Document the policy table, the Go model/usage endpoints, the Cloudflare
     user-agent requirement, and that failures fail closed with no model call.
   - Add an operator checklist step for every bot profile: current Go endpoint
     `https://opencode.ai/inference/go/v1`, `provider: opencode-go`, default
     `deepseek-v4.1-flash`, `agent.reasoning_effort: low` (scheduled scripts
     override per role), empty provider fallbacks, CLI toolsets disabled per
     draft PR #35, and Go console **Extra Usage / Use balance** off.
   - State that `hy4-flash` is approved for the triage priority classifier and
     that any further role-model switch requires operator approval and dry-run
     evidence.

## Verification

```bash
python3 scripts/model-policy/test_model_policy.py
python3 scripts/pr-bots/test_pr_bot_common.py
python3 scripts/pr-bots/test_pr_bot_run.py
python3 scripts/test_triage_digest.py
python3 scripts/test_test_triage_sweep.py
python3 scripts/pr-bots/test_publish_pr.py
python3 scripts/pr-bots/test_publish_issue.py
bash scripts/check-public.sh
git diff --check
```
