# Model policy and OpenCode Go guard

Every passive bot, triage, and CI-triage model call uses the lowest-cost
standard model that is part of the OpenCode Go subscription for that role, with
the lowest reasoning level that works. The deterministic guard in
`scripts/model-policy/model_policy.py` fails closed before any provider request
when the selection, profile, live Go catalog, or Go usage is not acceptable.

The policy is pinned in this repository. No script relies on profile defaults
for scheduled jobs, and no bot may silently use a Fast variant, an expensive
model, a non-Go provider, a fallback provider, or a model that has left the Go
plan.

## Pinned selections

Provider: `opencode-go`.

Approved standard models:

| Model id | Display name | Reasoning levels | Cost ceiling per 1M tokens |
| --- | --- | --- | --- |
| `deepseek-v4.1-flash` | DeepSeek V4.1 Flash 1214 | `low`, `high`, `max` | `$0.15` input / `$0.60` output |
| `hy4-flash` | Hy4.1 Flash | `none`, `high` | At or below the standard ceiling |

Role map (`ROLE_MODEL_POLICY` in `model_policy.py`):

| Job / role key | Model | Reasoning | Why |
| --- | --- | --- | --- |
| `triage-priority` (`triage-digest.py`) | `opencode-go/hy4-flash` | `none` | Cheapest standard Go chat model; one-token classification only |
| `test-triage` (`test-triage-sweep.py`) | `opencode-go/deepseek-v4.1-flash` | `high` | Root-cause grouping and code links; only runs with pending items |
| `docs-sync`, `guidance-auditor`, `code-cleaner` | `opencode-go/deepseek-v4.1-flash` | `low` | Small bounded edits with deterministic validators and checks |
| `dep-hygiene`, `ci-optimizer`, `test-gaps`, `security-scanner`, `architecture-drift` | `opencode-go/deepseek-v4.1-flash` | `high` | Manifest/lock, workflow, test, security, and architecture drift decisions need more care |
| `default` (interactive/on-demand rooms) | `opencode-go/deepseek-v4.1-flash` | `low` | Scheduled jobs override with explicit reasoning; keep room chat cheap |

`hy4-flash` is approved for the triage priority classifier only. Any further
role-model switch requires operator approval and dry-run evidence before
changing the role map.

Rejected selections include:

- `-fast`, `-ultra-fast`, and `#fast` variants of any model.
- Providers other than `opencode-go`, including `opencode/...` pay-as-you-go.
- Decision, embedding, or other non-`chat` entries used as chat models.
- Models missing from the approved catalog, missing `go.monthly_usage.go > 0`,
  or priced above the standard `$0.15` input / `$0.60` output ceiling.
- A reasoning level not advertised by the approved model or the live catalog.
- `limited_regions` entries unless the operator explicitly sets
  `BOT_GO_ALLOW_LIMITED_REGIONS=1`.

## Guard behavior

1. **Profile validation** reads
   `~/.hermes/profiles/<profile>/config.yaml` with a tiny dependency-free line
   parser (PyYAML is not installed on the bot machine). It requires:
   - `model.provider: opencode-go`
   - `model.default` in the approved models
   - `model.base_url` under `https://opencode.ai/inference/go` (the old
     `/zen/go` endpoint is rejected)
   - `agent.reasoning_effort` supported by the profile model
   - an empty or absent provider fallback section/setting

2. **Live Go verification** calls
   `https://opencode.ai/inference/go/v1/models` with
   `OPENCODE_GO_API_KEY` (from the environment, then the profile `.env`, never
   logged) and the explicit user agent
   `podverse-bots/1.0 (https://github.com/podverse/bots)`. The user agent is
   required because the endpoint rejects default Python `urllib` user agents
   with Cloudflare 1010. The selected id must be a `chat` model with positive Go
   monthly usage, supported reasoning, standard cost, and no unapproved region
   restriction. A successfully fetched catalog is cached for at most one hour in
   the profile job directory (`~/.hermes/jobs/<profile>/model-policy-models.json`,
   mode 600). Rejections are never cached.

3. **Usage ceilings** call
   `https://opencode.ai/inference/go/v1/usage` with the same user agent and
   require each period status to be `ok` and its percent below the limit:
   - rolling `< 50%` (`BOT_USAGE_MAX_ROLLING_PERCENT`)
   - weekly `< 75%` (`BOT_USAGE_MAX_WEEKLY_PERCENT`)
   - monthly `< 85%` (`BOT_USAGE_MAX_MONTHLY_PERCENT`)

   Overrides must be integers from 1 to 100. Missing data, non-`ok` status, or
   request failure refuses safely.

4. **Combined preflight** checks profile, role policy, live Go membership,
   reasoning support, and usage in that order. It returns only safe values:
   `{"ok": true, "model": "...", "reasoning": "...", "provider": "opencode-go"}`
   or `{"ok": false, "reason": "<safe-code>"}`. Refusal codes include
   `profile-*`, `role-unknown`, `model-*`, `go-key-missing`,
   `go-models-unavailable`, `go-models-malformed`, `usage-config`, `usage-*`,
   and `usage-unavailable` / `usage-malformed`.

On refusal, scripts make no provider request: PR bots return `SKIP_MODEL` with
exit 0, triage leaves the priority token empty so the existing draft path falls
back safely, and CI test triage refuses safely. Failures fail closed; no
fallback provider is used. Output and exceptions never contain API keys,
authorization headers, or raw response bodies.

## Guard command

```bash
python3 scripts/model-policy/model_policy.py \
  --profile podverse-code-cleaner --role code-cleaner

python3 scripts/model-policy/model_policy.py \
  --profile podverse-triage --role triage-priority --json
```

Exit status is `0` for an accepted selection and `2` for a safe refusal.

Tests:

```bash
python3 scripts/model-policy/test_model_policy.py
```

## Operator profile setup

After code lands, normalize every bot profile on the operator's computer. Do
not paste credential values into issues, PRs, or logs.

For each profile:

1. Set the current Go endpoint and standard default, with empty provider
   fallbacks:

   ```yaml
   model:
     provider: opencode-go
     default: deepseek-v4.1-flash
     base_url: https://opencode.ai/inference/go/v1
   agent:
     reasoning_effort: low
   ```

   Scheduled scripts pass explicit per-role model, provider, and reasoning flags;
   the profile default stays at `deepseek-v4.1-flash` with `low` reasoning.

2. Keep provider fallbacks empty.
3. Disable CLI toolsets on every PR-bot profile:
   `hermes -p <profile> config set platform_toolsets.cli '[]'` and verify with
   `hermes -p <profile> tools list`.
4. Verify the credential names are present through `.env` or OpenBao without
   printing values.
5. In the OpenCode Go console, turn **Extra Usage / Use balance** off so
   reaching a limit blocks instead of billing, and confirm the active Go
   subscription covers the approved models.
6. If any job script is copied into a profile `scripts` or job `bin` directory,
   copy `scripts/model-policy/model_policy.py` beside it so the shared preflight
   imports without the repository checkout.
7. Run the guard command for each profile and role, dry-run each job
   (`--dry-run` must not call the model), and then run one live triage or
   CI-triage pass.

Do not enable PR-bot schedules until the queue/budget plan and label/cap work
are also in place.

## Operator decisions

- `hy4-flash` is approved for the triage priority classifier. Confirm it is
  acceptable before live rollout.
- Confirm any future cheaper or different role model before changing the role
  map; include dry-run comparison evidence.
