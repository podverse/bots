# Dep Hygiene

`dep-hygiene` is a passive PR-authoring maintenance bot that complements Renovate
by catching structural dependency hygiene issues across nextgen repositories:
lagging `org-shared` submodule pointers, clearly unused direct dependencies,
cross-tier dependency violations, workspace duplication, and root script drift.

## Identity and routing

| Field | Podverse & org-wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-dep-hygiene` | `metaboost-dep-hygiene` |
| Element room | **Dep Hygiene** in **Podverse bots** | **Dep Hygiene** in **MetaBoost bots** |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`), reasoning `high`; [model policy](model-policy.md) | Same |
| PR cap | Max 3 open bot PRs per repo across roles; max 3 per role (site-configurable) | Same |
| PR posture | Ready-for-review PR only; never draft | Same |

MetaBoost repositories (`podverse/metaboost`, `podverse/metaboost-registry`)
route to the MetaBoost bots space; Podverse repositories route to the Podverse
bots space. Each profile has its own job directory and state, and both spaces
share the single Podverse PR-bot App credentials.

## Scope boundaries vs Renovate

Renovate owns routine dependency version bumps and semver upgrade PRs. This bot
never duplicates that job and never opens a routine version-bump PR in response
to a newer release.

`dep-hygiene` owns structural dependency hygiene:

- **`org-shared` submodule lag:** detect when a consumer repository's
  `org-shared` gitlink is behind `podverse/org-shared` `main`, update the pointer,
  run `./org-shared/llm/link-into-consumer.sh`, verify
  `./org-shared/llm/scripts/check-submodule.sh`, and propose a clean sync PR.
- **Unused direct dependencies:** inspect `dependencies` and `devDependencies`
  for packages never imported or invoked by source, scripts, build tools, CLI
  binaries, plugins, or configs. Verify dynamic/plugin/CLI usage before proposing
  removal.
- **Architecture tier violations (`architecture-tier-dependencies`):** flag
  lower-tier packages importing or depending on higher-tier packages or apps.
  Routing: GitHub issue, not PR.
- **Workspace and bundle hygiene (`bundle-optimization`,
  `monorepo-root-scripts`):** spot duplicate packages across workspaces,
  client-bundle bloat from server-only imports, and drifted root script names
  between `podverse/podverse` and `podverse/metaboost`.

## org-shared sync flow

The deterministic sync flow is fail-closed:

1. Find the `org-shared` submodule in `.gitmodules` and read the recorded
   gitlink (`git rev-parse HEAD:org-shared`). Missing configuration or a missing
   gitlink stops cleanly without changes.
2. Resolve `podverse/org-shared` `main` and compare it with the recorded pointer.
   Equal pointers are `current`; a recorded commit that is an ancestor of
   upstream is `behind`; reversed ancestry is `ahead`; neither is `diverged`.
3. Ahead, diverged, and unknown pointers are left for manual resolution. Only a
   fast-forward `behind` pointer is synced.
4. Fetch upstream main into the submodule checkout, detach to the upstream
   commit, stage the gitlink (`org-shared`), run
   `./org-shared/llm/link-into-consumer.sh`, and stage the deterministic guidance
   symlinks under `.cursor/rules`, `.cursor/prompts`, `.cursor/skills`, and
   `.agents/skills`.
5. Verify with `./org-shared/llm/scripts/check-submodule.sh`. Any nonzero step
   aborts before publishing.
6. The PR contains only the `org-shared` pointer update and linked guidance
   symlink updates; mixing sync changes with dependency manifest edits is
   refused.

## Unused dependency analyzer and false-positive guards

The analyzer extracts static ES imports/exports, side-effect imports, CommonJS
`require` / `require.resolve`, literal dynamic `import()`, template-literal
imports without expressions, and CSS imports. It also checks `package.json`
scripts and `bin` entries, package names and common binary aliases in plugin and
tool configs, and subpath imports such as `package/subpath`.

Guards prevent false removals:

- Static and literal dynamic imports count as usage.
- Relative dynamic imports such as ``import(`./locales/${locale}`)`` are local
  and do not trigger package guards.
- Any unresolved non-relative dynamic `import()` or `require()` expression
  conservatively guards every remaining candidate so the bot never proposes
  removing a runtime-loaded package on a guess.
- `@types/*` packages are guarded because TypeScript can include them
  automatically via `tsconfig` `types`, triple-slash references, or ambient
  declarations.
- Ambiguous dynamic/plugin/CLI usage routes to an issue instead of guessing.

## Safe-removal checklist

Before proposing removal of a direct dependency:

1. Confirm it is declared in `dependencies` or `devDependencies` and is not a
   workspace package or a peer/optional contract.
2. Search source, tests, scripts, build tooling, plugin configs, `tsconfig`
   files, CSS imports, and `package.json` scripts/bin entries for direct, subpath,
   dynamic, and CLI usage.
3. Confirm the analyzer's `dynamic_imports` list is empty or every guarded
   package is accounted for manually; never remove a guarded dependency.
4. Remove only the manifest entry (and its lockfile update) as one focused
   change. Do not change application source logic or touch mobile standalone
   Expo lockfiles.
5. Require the full verification gate to pass: lint, type-check, build, and unit
   tests. If mobile verification is not explicitly configured and passing, refuse
   mobile lockfile changes.
6. Open a ready-for-review PR with the evidence and passed checks. If impact is
   ambiguous, open a deduped issue with options and open questions.

## Architecture tier graph

`parse_architecture_tiers` reads the tier table from
`.llm/context/architecture.md`; `check_tier_violations` combines workspace
`package.json` dependencies with source import edges and reports edges where a
lower-tier package (smaller tier number) depends on a higher-tier package or app.
Apps default above the highest table tier. Every tier violation routes to a
GitHub issue for operator architecture decisions, never to an automatic PR.

## PR vs issue routing

- **Ready-for-review PR:** clean `org-shared` pointer + symlink sync, clearly
  unused direct dependency removal that passes full lint + type-check + build +
  unit tests, or obvious root script-name alignment.
- **GitHub issue:** architecture tier refactors/violations, major dependency
  replacements, `npm audit` triage (`npm-audit`), workspace duplication or
  bundle decisions, missing mobile verification, or any lockfile overhaul across
  workspaces with ambiguous impact.
- **Skip:** routine semver bump that belongs to Renovate.
- **Private:** sensitive security or private finding; kept in local
  `private-findings.md`, never public.

## Strict guardrails

- Never duplicate Renovate's routine semver version-bump work.
- Must verify full build + type-check + unit tests after any `package.json` or
  lockfile change.
- Never touch mobile standalone Expo lockfiles unless mobile verification is
  explicitly configured and passing.
- Never change application source logic, SQL migrations, real `.env` files,
  secrets, deployed manifests, or generated output.
- Never commit real secret values, credentials, private URLs, or machine-specific
  hosts/paths.
- Open only ready-for-review PRs, never drafts; every bot PR carries `pr-bot`
  and `pr-bot:dep-hygiene` labels and respects the repo-wide and per-role open
  bot PR caps enforced by the harness. At cap the run skips quietly and advances
  rotation to the next repository.

## Good and rejected examples

Good:

- Fast-forward the `org-shared` submodule pointer and commit only the pointer
  plus guidance symlink updates produced by `link-into-consumer.sh`.
- Remove a direct dependency from `package.json` after confirming no static,
  dynamic, plugin, config, script, or CLI usage, with lint, type-check, build,
  and unit tests passing.
- Align an obviously drifted shared root script name between Podverse and
  MetaBoost when Podverse is the reference.

Rejected:

- Opening a version-bump PR for a newer semver release.
- Removing a package loaded by ``import(`@scope/${name}`)`` or a variable
  `require()` expression.
- Removing an `@types/*` package without tracing automatic TypeScript inclusion.
- Editing a mobile standalone Expo lockfile without mobile verification.
- Mixing an `org-shared` sync with `package.json` dependency removal.
- Fixing a tier violation by rewriting imports in a bot PR instead of opening
  an issue.

## Implementation and checks

- Role module: `scripts/pr-bots/roles/dep_hygiene.py`.
- Deterministic helpers: `detect_org_shared_lag`, `sync_org_shared`,
  `analyze_unused_dependencies`, `check_tier_violations`, `route_action`,
  `validate_patch`, and `run_verification`.
- Allowed patch paths: `package.json`, lockfiles (mobile standalone lockfiles
  only with explicit mobile verification), the `org-shared` gitlink, and linked
  guidance symlink paths.
- Unit tests: `scripts/pr-bots/test_dep_hygiene.py` cover the `org-shared` sync
  flow, dynamic-import false-positive guards, tier-violation routing to Issue,
  guardrails, and verification category enforcement.
- Pre-model gate: `prefilter` returns only manifests/pointers with deterministic
  findings from org-shared lag, unused dependencies, or tier violations (at most
  8 candidates); clean slices skip without a model call. Context caps are 8,000
  bytes per file and 32,000 bytes total; queue, usage, and budget controls are
  in [passive-queue.md](passive-queue.md).
- Requires the shared PR-bot harness in `scripts/pr-bots/` and the org-shared
  governance guidance in `podverse/org-shared` PR #165.

## Operator-only provisioning

Not performed by this implementation: creating the Podverse PR-bot GitHub App, storing OpenBao
keys, creating Element rooms/profiles, creating real site/state/private-findings
files, or running a dry-run/live bot pass. The operator configures the
`podverse-dep-hygiene` and `metaboost-dep-hygiene` profiles, fills the site check
commands (including build for dependency-changing repos), and runs the harness
dry-run and first live pass.
