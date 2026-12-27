# Test Coverage Gap Bot Plan (`test-gaps`)

## Goal

Passively inspect recently merged modules and critical business logic across Podverse organization nextgen repositories for missing high-value unit tests—especially authz, entitlement, validation, and boundary edge cases—and open small, **test-only** ready-for-review PRs (never touching production code).

## Identity & Routing

| Field | Podverse & Org-Wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-test-gaps` | `metaboost-test-gaps` |
| Element room | **Test Gaps** (in **Podverse bots** space) | **Test Gaps** (in **MetaBoost bots** space) |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) |
| PR cap | Max 3 open PRs per repo | Max 3 open PRs per repo |
| PR posture | Ready-for-review PR only (never draft) | Ready-for-review PR only (never draft) |

## What It Targets

Following `unit-test-priority-confident`, `unit-test-design-no-overgranularity`, `unit-test-new-code-gate`, and `unit-tests-security-authz-template`:

- **Auth, permission, and entitlement logic:** Missing allow/deny boundary tests for JWT/session helpers, membership/expiry gates, or role checks.
- **Core business helpers & parsers:** Untested error paths, boundary inputs, timezone/date edge cases (`time-format-local`), URL-state helpers, and redaction/sanitization functions.
- **Recent changes without accompanying tests:** Scans recently merged commits on the default branch for new non-trivial logic modules that lack unit coverage.

## Strict Non-Goals & Guardrails

- **Test files ONLY:** This bot is strictly forbidden from modifying production source files. If writing a test exposes a real bug in production code, the bot does **not** patch production code—it opens a **GitHub Issue** (or private security escalation if security-sensitive) describing the bug and reproduction case.
- **Confident, not overgranular:** Follows `unit-test-design-no-overgranularity`—never writes brittle tests that assert private implementation details, trivial getters, or mock everything into tautologies.
- **Fast & deterministic:** Every added test must pass repeatedly (run twice to catch flakes), stay well within `test-timeout-budget` (default 10s), and require zero network or external service access.
- **Operator readability:** Test names, fixtures, and assertions must be concise and easy for a human operator to read and maintain.

## PR vs Issue Routing

- **Open Ready-for-Review PR:** Clean, focused test-only PR covering clear behavioral/authz/edge-case gaps where all tests pass twice plus lint and type-check.
- **Open GitHub Issue (instead of PR):** Test authoring reveals a genuine production bug, ambiguous expected behavior, or a module that needs refactoring for testability before meaningful unit tests can be added.

## Deliverables (Implementation Phase)

1. `docs/test-gaps.md` — test-only policy, quality rubric (confident vs overgranular), and bug-discovery escalation flow.
2. `scripts/pr-bots/roles/test_gaps.py` — recent-commit/coverage gap selector, strict diff filter (rejects any non-test file path), double-run flake check, and PR-vs-Issue router.
3. Unit tests verifying non-test-path rejection, flake-check enforcement, and bug-to-Issue escalation.
4. Dependencies: requires `pr-bot-harness` and `podverse/org-shared` PR #165.
