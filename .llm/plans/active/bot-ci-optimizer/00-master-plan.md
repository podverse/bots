# CI & Workflow Optimizer Bot Plan (`ci-optimizer`)

## Goal

Passively audit GitHub Actions workflows, Dockerfiles, and test configurations across Podverse organization nextgen repositories to eliminate wasted CI time, prevent flaky/slow anti-patterns, and keep build/runtime configs aligned with org standards—without breaking pipelines or weakening checks.

## Identity & Routing

| Field | Podverse & Org-Wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-ci-optimizer` | `metaboost-ci-optimizer` |
| Element room | **CI Optimizer** (in **Podverse bots** space) | **CI Optimizer** (in **MetaBoost bots** space) |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) |
| PR cap | Max 3 open PRs per repo | Max 3 open PRs per repo |
| PR posture | Ready-for-review PR only (never draft) | Ready-for-review PR only (never draft) |

## What It Audits

- **GitHub Actions hygiene (`github-actions-yaml`, `org-ci-and-secrets-standard`):** Missing dependency/build caches, redundant checkout/install steps, missing `concurrency:` cancel-in-progress on PR workflows, unquoted markdown/star YAML pitfalls, and workflow parity drift between Podverse and MetaBoost.
- **Docker build & runtime parity (`docker-runtime-workspace-parity`, `lighthouse-docker-sync`):** Verifies runtime stages copy every imported workspace package, layer ordering maximizes cache hits, and `.dockerignore` excludes unnecessary build context.
- **Test & E2E efficiency (`e2e-efficiency-anti-patterns`, `test-timeout-budget`, `mobile-maestro-timeouts`):** Flags cold-start bloat, arbitrary sleeps/optional-wait stalls, excessive CI retries, undocumented >10s test timeouts, and Maestro waits that ignore the `TIMEOUT_*` ladder.
- **Build-order consistency (`build-order`):** Checks that monorepo build scripts and CI build steps stay dependency-safe.

## PR vs Issue Routing

- **Open Ready-for-Review PR:** Small, clearly safe workflow/Dockerfile/test-config improvements (e.g., adding missing `concurrency:` group, fixing YAML heredoc, replacing hardcoded Maestro timeout with shared `TIMEOUT_*`, fixing a missing workspace copy in a Dockerfile) verified by YAML/actionlint/lint/unit checks.
- **Open GitHub Issue (instead of PR):** Larger CI restructuring, job-sharding proposals, or changes touching OpenBao/OIDC/deployment workflows where operator review and live CI validation are required first.

## Strict Guardrails

- Never weakens test assertions, skips test suites, or disables security/lint gates to make CI faster.
- Never modifies OpenBao JWT role bindings, Tailscale WIF configs, or production/staging deploy credentials in a PR (escalate as an Issue instead).
- Always pins any touched third-party GitHub Action to a full 40-character commit SHA.

## Deliverables (Implementation Phase)

1. `docs/ci-optimizer.md` — audit scope, protected workflow boundaries, and verification checklist.
2. `scripts/pr-bots/roles/ci_optimizer.py` — workflow/Dockerfile/test-config scanner, YAML & actionlint validator, and PR-vs-Issue router.
3. Unit tests covering protected OIDC/deploy-workflow blocking, SHA-pin enforcement, and anti-pattern detection.
4. Dependencies: requires `pr-bot-harness` and `podverse/org-shared` PR #165.
