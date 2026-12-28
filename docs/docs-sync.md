# Docs Sync

`docs-sync` is a passive PR-authoring maintenance bot that detects and fixes
drift between code and documentation/contracts across nextgen repositories,
with zero runtime behavior changes.

## Identity and routing

| Field | Podverse & org-wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-docs-sync` | `metaboost-docs-sync` |
| Element room | **Docs Sync** in **Podverse bots** | **Docs Sync** in **MetaBoost bots** |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`), reasoning `low`; [model policy](model-policy.md) | Same |
| PR cap | Max 3 open bot PRs per repo across roles; max 3 per role (site-configurable) | Same |
| PR posture | Ready-for-review PR only; never draft | Same |

MetaBoost repositories (`podverse/metaboost`, `podverse/metaboost-registry`)
route to the MetaBoost bots space; Podverse repositories route to the Podverse
bots space. Each profile has its own job directory and state, and both spaces
share the single Podverse PR-bot App credentials.

## Contract checklist

- **OpenAPI parity:** compare implemented routes/DTOs/auth metadata with OpenAPI
  specs and fix unambiguous path, field, or documentation drift.
- **Environment and config defaults:** check env keys in code/config against
  `.env.example` and K8s env template files, including matching defaults and
  formatting rules from the shared env/default guidance.
- **Startup validation order:** keep documented startup validation order aligned
  with the config validation sections.
- **Documentation conventions:** broken or stale local markdown links, accidental
  nested README files, machine-absolute paths, and references to renamed or
  removed commands/scripts/files.
- **Migration readiness markers:** keep K8s readiness migration marker env vars
  aligned with the latest linear SQL migration names, without editing migrations.

## Allowed paths

The deterministic validator accepts only:

- `.env.example` and `.env.template` files.
- K8s env template files under `infra/k8s/` ending in `.env`,
  `.env.example`, or `.env.template`.
- OpenAPI specs (`openapi*` with `.yml`, `.yaml`, or `.json` suffix).
- Markdown/MDX documentation outside `.agents/`, `.cursor/`, `.llm/`,
  `node_modules/`, and `AGENTS.md`.

Runtime source files, SQL migrations, dependency manifests/lockfiles, deployed
secret manifests, real `.env` files, and generated artifacts are refused.

## Deterministic pre-checks

The role module provides deterministic helpers used as evidence before model
patching:

- `check_markdown_links(repo_dir, paths)` finds broken local markdown links,
  ignoring external URLs and anchors.
- `env_key_diff(example_text, config_text)` reports config env keys missing from
  the example and keys present only in the example.
- `openapi_route_diff(spec_text, code_text)` compares normalized OpenAPI paths
  with recognized app/router route declarations.

## PR vs issue routing

- **Ready-for-review PR:** objective drift (a broken local link, missing
  `.env.example` default that matches code, OpenAPI route mismatch, formatting or
  convention fix) that passes all configured checks and touches allowed paths.
- **GitHub issue:** code and documentation disagree in a way where it is unclear
  whether code or docs are the source of truth, or the fix requires runtime code
  changes or a larger contract decision.

## Strict guardrails

- Never modify runtime business logic or SQL migrations.
- Never commit real secret values, credentials, private URLs, or machine-specific
  hosts/paths.
- Never edit `.llm/plans/` or guidance files owned by `guidance-auditor` and the
  shared org guidance.
- Redaction and the shared verification gate still run before any push/PR.

## Implementation and checks

- Role module: `scripts/pr-bots/roles/docs_sync.py`.
- Shared guardrail adjustment: `pr_bot_common.py` allows `.env.example` and
  `.env.template` only for the `docs-sync` role, while still denying real `.env`
  files, secrets, migrations, and unrelated roles.
- Unit tests cover link checking, env-key diffing, OpenAPI route diffing, and
  runtime-code/migration guardrails.
- Pre-model gate: `prefilter` returns only markdown/spec/env-example files with
  broken-link, env-key diff, or OpenAPI route diff findings (at most 8
  candidates); clean slices skip without a model call. Context caps are 8,000
  bytes per file and 32,000 bytes total; queue, usage, and budget controls are
  in [passive-queue.md](passive-queue.md).
