# Dependency & `org-shared` Hygiene Bot Plan (`dep-hygiene`)

## Goal

Complement Renovate (which handles version bumps) by passively catching structural dependency hygiene issues across Podverse organization nextgen repositories: unused dependencies, cross-tier dependency violations, workspace duplication, and lagging `org-shared` submodule pointers.

## Identity & Routing

| Field | Podverse & Org-Wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-dep-hygiene` | `metaboost-dep-hygiene` |
| Element room | **Dep Hygiene** (in **Podverse bots** space) | **Dep Hygiene** (in **MetaBoost bots** space) |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) |
| PR cap | Max 3 open PRs per repo | Max 3 open PRs per repo |
| PR posture | Ready-for-review PR only (never draft) | Ready-for-review PR only (never draft) |

## What It Audits

- **`org-shared` submodule lag:** Detects when a consumer repo's `org-shared` submodule pointer is behind `podverse/org-shared` `main`, updates the pointer, runs `./org-shared/llm/link-into-consumer.sh`, verifies `./org-shared/llm/scripts/check-submodule.sh`, and opens a clean sync PR.
- **Unused dependencies & dead packages:** Identifies `dependencies` / `devDependencies` declared in `package.json` that are never imported or invoked by scripts, build tools, or configs (verifying dynamic/plugin/CLI usage before proposing removal).
- **Architecture tier violations (`architecture-tier-dependencies`):** Flags lower-tier packages importing or depending on higher-tier packages/apps.
- **Workspace & bundle hygiene (`bundle-optimization`, `monorepo-root-scripts`):** Spots duplicate packages across workspaces, client-bundle bloat from server-only imports, or drifted root script names between `podverse/podverse` and `podverse/metaboost`.

## PR vs Issue Routing

- **Open Ready-for-Review PR:** Clean `org-shared` submodule + symlink syncs, clearly unused direct dependencies whose removal passes full lint + type-check + build + unit tests, or obvious script-name alignment.
- **Open GitHub Issue (instead of PR):** Architecture tier refactors, major dependency replacements, `npm audit` triage decisions (`npm-audit`), or anything requiring a lockfile overhaul across workspaces with ambiguous impact.

## Strict Guardrails

- Never duplicates Renovate's job (does not open routine semver version-bump PRs).
- Must verify full build + type-check + unit tests after any `package.json` or lockfile change.
- Never touches mobile standalone Expo lockfiles unless mobile verification is explicitly configured and passing.

## Deliverables (Implementation Phase)

1. `docs/dep-hygiene.md` — scope boundaries vs Renovate, `org-shared` sync flow, and safe-removal checklist.
2. `scripts/pr-bots/roles/dep_hygiene.py` — `org-shared` lag detector, unused-dep analyzer, tier-graph checker, and verification runner.
3. Unit tests covering `org-shared` sync flow, dynamic-import false-positive guards, and tier-violation routing to Issue.
4. Dependencies: requires `pr-bot-harness` and `podverse/org-shared` PR #165.
