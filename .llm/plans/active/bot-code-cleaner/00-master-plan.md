# Code Cleaner Bot Plan (`code-cleaner`)

## Goal

Passively scan Podverse organization nextgen repositories for small, focused, zero-behavior-change improvements that make the codebase **DRY, tidy, and friendly for human operators to read and maintain**—without sacrificing application performance or changing functionality.

## Identity & Routing

| Field | Podverse & Org-Wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-code-cleaner` | `metaboost-code-cleaner` |
| Element room | **Code Cleaner** (in **Podverse bots** space) | **Code Cleaner** (in **MetaBoost bots** space) |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) |
| PR cap | Max 3 open PRs per repo | Max 3 open PRs per repo |
| PR posture | Ready-for-review PR only (never draft) | Ready-for-review PR only (never draft) |

## What It Targets (High-Confidence PRs)

Countering common AI-generated code clutter while keeping diffs easy for an operator to review:

- **DRY consolidation:** Extracting genuinely duplicated helpers, constants, validation schemas, or formatting logic into the appropriate shared module/package (respecting `architecture-tier-dependencies` and `reuse-beyond-components`).
- **Operator readability:** Simplifying needlessly verbose wrappers, deeply nested conditionals, redundant intermediate variables, or overly fragmented single-use helpers that hurt readability without adding clarity.
- **Module & import hygiene:** Removing dead exports, unused imports/types, redundant re-export aliases (`prefer-named-exports`), and fixing tier-import conventions (`import-specifiers-tiered`).
- **Repo convention alignment:** Enforcing established patterns such as `styles-source-of-truth`, `reusable-components`, `i18n-user-facing-strings`, `time-format-local`, and `ui-copy-casing` where the fix is unambiguous and behavior-preserving.

## Strict Non-Goals & Guardrails

- **Zero functional changes:** Must never alter business logic, API contracts, database queries/semantics, or user-visible behavior.
- **Zero performance regressions:** Must not replace fast paths with heavier abstractions, extra allocations in hot loops, or extra network/DB round-trips.
- **No over-engineering:** Do not create speculative abstractions for code that only appears twice with subtle differences; readability beats cleverness.
- **No churn:** Never reformat untouched files, never touch SQL migrations, `.env*`, SOPS/secrets, or generated artifacts.
- **Size & complexity cap:** Prefer small, single-concern PRs (target <= 8 files and low cyclomatic diff; larger line counts allowed only when mechanical and trivial to review, such as deduplicating a repeated block across call sites).

## PR vs Issue Routing

- **Open Ready-for-Review PR:** High confidence the operator will approve, behavior is provably unchanged, and repo lint + type-check + targeted unit tests all pass.
- **Open GitHub Issue (instead of PR):** The bot spots a meaningful DRY/readability/architecture issue (e.g., two competing patterns in a module, a cross-package extraction with unclear ownership, or a cleanup that might touch behavior/performance) and wants the operator to choose the direction.

## Deliverables (Implementation Phase)

1. `docs/code-cleaner.md` — job contract, prompt rules, repo-slice rotation, examples of good vs rejected PRs.
2. `scripts/pr-bots/roles/code_cleaner.py` — role prompt, candidate-file selector (prioritizing recently modified files and high-duplication modules), and role-specific diff validator.
3. Unit tests covering candidate selection, guardrail rejection (behavior/migration/oversized diffs), and PR-vs-Issue routing.
4. Dependencies: requires `pr-bot-harness` and `podverse/org-shared` PR #165.
