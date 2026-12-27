# 01 — Go Model Guard and Usage Client

**Model:** DeepSeek V4.1 Flash 1214 · **Reasoning:** high

Implement a deterministic, dependency-free guard shared by all passive bot
entry points. It must reject a model before any provider request if the model
is not a standard chat model currently included in OpenCode Go.

## Files

- New: `scripts/model-policy/model_policy.py`
- New: `scripts/model-policy/test_model_policy.py`
- New: `docs/model-policy.md`
- Update: `README.md`, `docs/pr-bot-harness.md`, `docs/triage.md`,
  `docs/test-triage.md` to link the policy and list the guard commands.

## Behavior

1. **Pinned approvals** in `model_policy.py`:
   - `PROVIDER = "opencode-go"`.
   - `APPROVED_MODELS` with display names, reasoning levels, and a standard
     cost ceiling at or below DeepSeek V4.1 Flash 1214's observed `$0.15`
     input / `$0.60` output per 1M tokens:
     - `deepseek-v4.1-flash` (effort `low`, `high`, `max`)
     - `hy4-flash` (effort `none`, `high`)
   - `ROLE_MODEL_POLICY` mapping every role/job key to `(model, reasoning)`
     from `00-master-plan.md`, including the triage priority job and CI
     triage.
   - Banned suffixes/segments: `-fast`, `-ultra-fast`, and `#fast`; reject any
     provider other than `opencode-go`; reject model ids not in
     `APPROVED_MODELS` or not matching the requested role policy.
2. **Profile validation** (`verify_profile(profile, profile_dir=None)`):
   - Parse `~/.hermes/profiles/<profile>/config.yaml` with a tiny line parser
     (do not add PyYAML; it is not installed on the bot machine).
   - Require `model.provider` == `opencode-go`, `model.default` in approved
     models, `model.base_url` starting with
     `https://opencode.ai/inference/go` (reject `/zen/go` after rollout or any
     non-Go URL), and `agent.reasoning_effort` in the pinned supported levels.
   - Reject a non-empty `fallback` section or fallback provider/model setting.
   - Return safe values only; never include credentials or headers.
3. **Live Go verification** (`fetch_go_models`, `verify_go_model`):
   - Read `OPENCODE_GO_API_KEY` from the environment; if absent read it from
     the profile `.env` file without logging the value.
   - Request `https://opencode.ai/inference/go/v1/models` with the explicit
     user agent `podverse-bots/1.0 (https://github.com/podverse/bots)` and a
     bounded timeout. Accept an injectable HTTP getter for tests.
   - Locate the selected id in `data`. Reject unless `type == "chat"`,
     `go.monthly_usage.go` is present and greater than 0,
     `capabilities.reasoning.effort` contains the requested reasoning (or the
     capability is supported and the selected value is supported), and the
     model's `cost.text.input.price` and `cost.text.output.price` are within
     the standard ceiling. Reject `limited_regions` if present and true unless
     an explicit operator override is configured.
   - Cache the successfully fetched model list for at most one hour in the
     operator state directory; never cache a rejection. On network error,
     malformed response, or missing key, fail closed: return a safe refusal
     and do not call the model.
4. **Usage ceiling** (`check_go_usage(profile, thresholds, getter=None)`):
   - Request `https://opencode.ai/inference/go/v1/usage` with the same user
     agent; read `rolling`, `weekly`, and `monthly` `{status, percent}`.
   - Defaults: rolling < 50%, weekly < 75%, monthly < 85% (env overrides
     `BOT_USAGE_MAX_ROLLING_PERCENT`, `BOT_USAGE_MAX_WEEKLY_PERCENT`,
     `BOT_USAGE_MAX_MONTHLY_PERCENT`, valid 1–100). Fail closed if status is
     not `ok`, percent is missing, or the request fails.
   - Return safe refusal codes such as `usage-rolling`, never JSON bodies or
     keys.
5. **Combined preflight** (`preflight(profile, role_key)`):
   - Validate profile, role policy, live Go membership, reasoning support, and
     usage thresholds in that order.
   - Return `{"ok": True, "model": ..., "reasoning": ..., "provider":
     "opencode-go"}` or `{"ok": False, "reason": "<safe-code>"}`.
   - Expose a CLI for scripts and operator checks: `--profile`, `--role`,
     `--json`; exit 2 on refusal with a safe message. No secrets in output.
6. **Tests** in `test_model_policy.py`:
   - Accepts approved DeepSeek and Hy4.1 flash selections with supported
     reasoning.
   - Rejects `deepseek-v4.1-flash-fast`, `-ultra-fast`, `#fast`, expensive
     models, `opencode/deepseek-v4.1-flash`, non-chat/decision/embedding
     entries, missing Go monthly usage, unsupported reasoning, and a profile
     with a fallback or non-Go base URL.
   - Rejects when models endpoint returns HTTP/URL failure or malformed JSON;
     verifies the explicit User-Agent header is sent.
   - Rejects each usage threshold status/percent case and missing usage data.
   - Never writes the API key or Authorization value to logs or exceptions.

## Verification

```bash
python3 scripts/model-policy/test_model_policy.py
python3 scripts/pr-bots/test_pr_bot_common.py
python3 scripts/pr-bots/test_pr_bot_run.py
bash scripts/check-public.sh
git diff --check
```
