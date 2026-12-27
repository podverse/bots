# Docs & Contract Sync Bot Plan (`docs-sync`)

## Goal

Passively detect and fix drift between code and documentation/contracts across Podverse organization nextgen repositories—keeping OpenAPI specs, `.env.example` / K8s env defaults, startup validation order, and operator docs accurate with zero runtime risk.

## Identity & Routing

| Field | Podverse & Org-Wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-docs-sync` | `metaboost-docs-sync` |
| Element room | **Docs Sync** (in **Podverse bots** space) | **Docs Sync** (in **MetaBoost bots** space) |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) |
| PR cap | Max 3 open PRs per repo | Max 3 open PRs per repo |
| PR posture | Ready-for-review PR only (never draft) | Ready-for-review PR only (never draft) |

## What It Audits

- **OpenAPI parity (`openapi-sync`):** Compares HTTP routes, request/response DTOs, and auth middleware against OpenAPI specs and fixes missing/drifted fields or paths.
- **Env & config parity (`env-defaults-match-code`, `env-file-formatting`, `startup-validation-env-order`):** Checks that every env var with a code fallback shows its default in `.env.example` and K8s env templates, follows double-quote vs unquoted K8s formatting rules, and matches startup validation section order.
- **Documentation conventions (`documentation-conventions`):** Flags accidental subdirectory `README.md` files, broken cross-tree links, machine-absolute paths, or docs referencing renamed scripts/commands/files.
- **Migration readiness markers (`migration-readiness-marker-sync`):** Checks that K8s readiness migration marker env vars stay aligned with the latest linear SQL migration.

## PR vs Issue Routing

- **Open Ready-for-Review PR:** Objective contract/doc drift (broken links, missing `.env.example` default that matches code, OpenAPI field mismatch, formatting/convention fix) that passes Prettier/lint/schema validation.
- **Open GitHub Issue (instead of PR):** Code and docs disagree in a way where it is unclear whether the code or the doc is the intended source of truth.

## Strict Guardrails

- Never modifies runtime business logic or SQL migrations (docs, OpenAPI specs, and `.env.example` / template files only).
- Never commits real secret values or machine-specific hosts/paths.
- Never edits `.llm/plans/` files.

## Deliverables (Implementation Phase)

1. `docs/docs-sync.md` — contract checklist, allowed file patterns, and verification rules.
2. `scripts/pr-bots/roles/docs_sync.py` — deterministic pre-checks (broken markdown links, `.env.example` key diff vs config, OpenAPI route diff) paired with DeepSeek V4.1 Flash 1214 patch generation.
3. Unit tests covering env-diff detection, link checking, and guardrails blocking runtime-code edits.
4. Dependencies: requires `pr-bot-harness` and `podverse/org-shared` PR #165.
