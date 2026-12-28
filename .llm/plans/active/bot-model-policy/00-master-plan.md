# Model Policy and OpenCode Go Guard Plan

## Issue

#43 — Pin passive bots to standard OpenCode Go models with a fail-closed Go plan guard.

## Goal

Every passive bot, triage, and CI-triage model call must use the lowest-cost
appropriate **standard** model that is currently part of the OpenCode Go
subscription, with the lowest reasoning level that works. No bot may silently
use a Fast variant, an expensive model, a non-Go provider, a fallback provider,
or a model that has dropped out of the Go plan.

## Assessment findings

- All 21 Hermes profiles on the bot machine currently point at
  `opencode-go/deepseek-v4.1-flash` (standard, not Fast), with
  `agent.reasoning_effort: medium`. DeepSeek V4.1 Flash 1214 advertises
  `low`, `high`, and `max`; pin an explicit supported level per call.
- Profiles still use `https://opencode.ai/zen/go/v1`; the current documented Go
  endpoint is `https://opencode.ai/inference/go/v1`. Normalize during rollout.
- Scripts rely on profile defaults: `pr_bot_run.py` and
  `test-triage-sweep.py` do not pass `--model`/`--provider`/`--reasoning`, and
  `triage-digest.py` makes a per-alert call with a 25 second budget.
- No runtime check verifies that a chosen model is still in Go or is a chat
  model. A deleted/moved model or a profile fallback could send requests to a
  paid or non-Go route.
- We verified on the runner that the Go API supports the guard:
  - `GET https://opencode.ai/inference/go/v1/models` with
    `Authorization: Bearer <OPENCODE_GO_API_KEY>` returns each Go model's
    `type`, `capabilities.reasoning.effort`, `cost`, and
    `go.monthly_usage.go`.
  - `GET https://opencode.ai/inference/go/v1/usage` returns `rolling`,
    `weekly`, and `monthly` percent/status.
  - The endpoint rejects default Python `urllib` user agents with Cloudflare
    1010; send an explicit product user agent such as
    `podverse-bots/1.0 (https://github.com/podverse/bots)`.
- Observed usage before PR-bot schedules exist: rolling 5%, weekly 43%,
  monthly 10%. Weekly headroom is limited, so the guard must also enforce
  usage ceilings before adding scheduled PR bots.

## Model policy

The model is the ceiling, not a target: use the cheapest standard Go chat model
that can reliably do the job. `deepseek-v4.1-flash` is the default because it
is proven for code decisions and is not a Fast variant.

| Job / role | Model | Reasoning | Rationale |
| --- | --- | --- | --- |
| Alpha triage priority token (`triage-digest.py`) | `opencode-go/hy4-flash` (Hy4.1 flash) | `none` | Cheapest standard Go chat model observed ($0.07/$0.281 per 1M, $100 monthly usage, effort `none`/`high`); one-token classification only |
| CI test triage (`test-triage-sweep.py`) | `opencode-go/deepseek-v4.1-flash` | `high` | Root-cause grouping and code links; only runs when pending items exist |
| `docs-sync`, `guidance-auditor`, `code-cleaner` | `opencode-go/deepseek-v4.1-flash` | `low` | Small bounded edits with deterministic validators and checks |
| `dep-hygiene`, `ci-optimizer`, `test-gaps`, `security-scanner` | `opencode-go/deepseek-v4.1-flash` | `high` | Manifest/lock, workflow, test, and security decisions need more care |
| Profile default for interactive/on-demand rooms | `opencode-go/deepseek-v4.1-flash` | `low` | Scheduled jobs override with explicit reasoning; keep room chat cheap |

Notes:

- Do not use `-fast` or `-ultra-fast` variants, `#fast`, any `opencode/...`
  pay-as-you-go provider, decision/embedding models as chat, or any model whose
  listed input/output price exceeds the DeepSeek V4.1 Flash 1214 standard
  ceiling.
- `hy4-flash` at `high` may be evaluated later for `docs-sync` and
  `guidance-auditor` only after a dry-run comparison; keep DeepSeek for code
  and security roles until then.
- Operator account setting: turn off OpenCode Go **Extra Usage / Use balance**
  so hitting a limit blocks instead of billing. Keep provider fallbacks empty.
- Keep the approved models working within the workspace's existing settings;
  do not record account privacy or region settings in the repository.

## Deliverables

1. **01-go-model-guard.md** — shared deterministic model policy, Go model-list
   and usage client, profile validation, fail-closed behavior, and unit tests.
2. **02-role-model-routing.md** — explicit model/provider/reasoning flags for
   PR bots, triage, and CI triage; docs and operator profile rollout.

## Rollout

1. Land the guard and tests; run all PR-bot unit tests plus the public-repo
   check.
2. On the bot machine, update each profile to the documented Go endpoint,
   standard model, supported reasoning, `platform_toolsets.cli: []`, and no
   fallbacks; verify credential names without printing values.
3. Run dry-runs for each job (`--dry-run` must not call the model) and one live
   triage/CI-triage pass. Confirm the guard rejects a deliberately Fast model
   and an over-threshold usage fixture in tests, not in production.
4. Do not enable PR-bot schedules until the queue/budget plan (#44) and cap
   labels (#45) are also in place.

## Handoff

- **Done:** Assessment captured and model policy plan written. Implemented
  phases 01 and 02 in `podverse/bots` PR #52 (`da74510`), with follow-up usage
  response-shape fix in PR #54 (`e642082`). Operator rollout completed:
  profiles normalized, Go console checks confirmed (Use balance off, paid
  training off, China-hosting/Global opt-in kept off), all 21 guard checks
  passed, all seven PR-bot dry-runs passed, and one live CI-triage pass
  completed.
- **Next agent work:** None for model policy. This plan-only draft PR #48
  stays draft and unmerged; PR-bot schedules remain blocked by #44 and #42
  setup.
- **Operator decisions:** Resolved — `hy4-flash` is approved for the triage
  priority token only; keep the workspace's China-hosting/Global opt-in off;
  any future cheaper or different role model requires operator approval and
  dry-run evidence before changing the role map.
- **Operator actions:** None remaining for this plan. Keep this plan-only PR
  draft and unmerged; remove merged implementation worktrees when convenient.
  Never paste keys into issues or PRs.
- **Open questions and blockers:** None for model policy code; PR-bot
  schedules remain blocked by #44 and #42 setup. #45 label/cap work landed via
  PR #51.
