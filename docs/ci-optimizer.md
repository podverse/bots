# CI Optimizer

`ci-optimizer` is a passive PR-authoring maintenance bot that audits GitHub
Actions workflows, Dockerfiles, and test/E2E configuration across Podverse and
MetaBoost nextgen repositories. It proposes small, clearly safe changes that
remove wasted CI time, prevent flaky or slow anti-patterns, and keep build and
runtime configuration aligned with org standards without breaking pipelines or
weakening checks.

## Identity and routing

| Field | Podverse & org-wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-ci-optimizer` | `metaboost-ci-optimizer` |
| Element room | **CI Optimizer** in **Podverse bots** | **CI Optimizer** in **MetaBoost bots** |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`), reasoning `high`; [model policy](model-policy.md) | Same |
| PR cap | Max 3 open bot PRs per repo across roles; max 3 per role (site-configurable) | Same |
| PR posture | Ready-for-review PR only; never draft | Same |

MetaBoost repositories (`podverse/metaboost`, `podverse/metaboost-registry`)
route to the MetaBoost bots space; Podverse repositories route to the Podverse
bots space. Each profile has its own job directory and state, and both spaces
share the single Podverse PR-bot App credentials.

## Audit scope

- **GitHub Actions hygiene:** missing dependency/build caches, redundant checkout
  or install steps, missing `concurrency:` with `cancel-in-progress: true` on PR
  workflows, unquoted markdown/star YAML pitfalls, and workflow parity drift
  between Podverse and MetaBoost.
- **Docker build and runtime parity:** runtime stages copy every imported
  workspace package, layer ordering maximizes cache hits, and `.dockerignore`
  excludes unnecessary build context such as `.git` and `node_modules`.
- **Test and E2E efficiency:** cold-start bloat, arbitrary sleeps or optional-wait
  stalls, excessive CI retries, undocumented test timeouts over 10 seconds, and
  Maestro waits that use hardcoded timeouts instead of the shared `TIMEOUT_*`
  ladder.
- **Build-order consistency:** monorepo build scripts and CI build steps stay
  dependency-safe.

## Protected workflow boundaries

The deterministic validator refuses PR edits to protected OIDC, OpenBao,
Tailscale WIF, and deployment workflows. Protected paths include workflow files
whose name contains deploy, deployment, release, production, staging, OpenBao,
OIDC, Tailscale, Vault, WIF, Terraform, provision, or publish markers. A
workflow is also protected when its content references:

- `id-token: write` or other OIDC trust setup.
- OpenBao or Vault auth commands and bindings.
- Tailscale, WIF, or workload identity configuration.
- Cloud OIDC login actions (`google-github-actions/auth`,
  `aws-actions/configure-aws-credentials`, `azure/login`).
- A production or staging deployment `environment:`.

Protected findings are routed to a deduped GitHub issue so the operator can
review and validate them with live CI. The bot never modifies OpenBao JWT role
bindings, Tailscale WIF configs, or production/staging deploy credentials in a
PR.

## Allowed paths and strict guardrails

The deterministic validator accepts only PR changes to:

- GitHub Actions workflow files under `.github/workflows/` that are not
  protected.
- Dockerfiles (`Dockerfile`, `Dockerfile.*`, `*.dockerfile`, `Containerfile`)
  and `.dockerignore`.
- Test configuration files (`jest.config.*`, `vitest.config.*`,
  `playwright.config.*`, `cypress.config.*`, `karma.conf.*`, `.mocharc.*`,
  `pytest.ini`, `tox.ini`).
- Maestro flow YAML under `.maestro/`, `maestro/`, or `maestro-e2e/` paths.

Strict guardrails:

- Never weaken test assertions, skip or disable test suites, or disable
  security/lint gates to make CI faster. The validator blocks added skip flags,
  `continue-on-error: true`, `if: false`, `|| true`, lint-disable markers, and
  removed assertion or verification-gate commands.
- Never touch runtime source, package manifests/lockfiles, SQL migrations,
  deployed secret manifests, real `.env` files, or other roles' files.
- Always pin any touched third-party GitHub Action to a full 40-character commit
  SHA. Local `./` actions and `docker://` references are exempt. Tag, branch, and
  short-SHA references are refused.
- Prefer a single-concern PR touching at most 8 files. Larger CI restructuring,
  job sharding, or anything needing live CI or operator validation goes to an
  issue.

## Deterministic scanner and anti-pattern rules

The role module exports deterministic helpers used as evidence before model
patching:

- `scan_text(path, text)` and `scan_repository(repo_dir, paths)` report
  anti-patterns including `missing-pr-concurrency`,
  `missing-dependency-cache`, `redundant-checkout`, `redundant-install`,
  `unquoted-star-yaml`, `excessive-ci-retries`, `arbitrary-sleep`,
  `timeout-requires-documentation`, `maestro-hardcoded-timeout`,
  `maestro-optional-wait`, `docker-copy-all-before-install`,
  `missing-runtime-workspace-copy`, `missing-dockerignore`, and
  `incomplete-dockerignore`.
- `missing_workspace_copies(path, dockerfile_text, workspace_paths)` compares
  workspace package paths discovered from root `package.json` with the final
  runtime stage copy set.
- `find_unpinned_actions(text)` reports remote `uses:` references without a full
  40-character SHA, and `is_protected_workflow(path, content)` identifies the
  protected OIDC/OpenBao/Tailscale/deploy boundary.
- `route_action(...)` maps confidence, check status, protected workflow, large
  restructuring, gate weakening, and sensitivity signals to `pr`, `issue`,
  `private`, or `skip`.

## YAML and actionlint validation

Every configured repository check list should run YAML validation, `actionlint`
when the repository installs it, and the repository's own lint, targeted unit
test, and public-text verification commands. The role module provides:

- `validate_yaml_text(text, path)` for dependency-free YAML sanity checks
  (tab indentation and unquoted `*` globs).
- `validate_workflow_text(path, text)` for YAML sanity plus full-SHA action pin
  checks.
- `run_actionlint(repo_dir, paths, ...)` and
  `validate_repository_workflows(repo_dir, paths, ...)` to invoke `actionlint`
  when available and return a deterministic result for the harness evidence.

The shared harness verification gate still applies the patch in an isolated
scratch clone, runs every configured check in order, scans public text for
secrets, and aborts with no push or PR on any failure.

## PR vs issue routing

- **Ready-for-review PR:** a small, clearly safe workflow, Dockerfile, or
  test-config improvement such as adding a missing `concurrency:` group, fixing
  an unquoted YAML glob, replacing a hardcoded Maestro timeout with shared
  `TIMEOUT_*`, or fixing a missing workspace copy in a Dockerfile. All
  deterministic checks pass, the patch stays within allowed paths and limits,
  and no protected boundary is touched.
- **GitHub issue:** larger CI restructuring, job-sharding proposals, changes
  touching OpenBao/OIDC/Tailscale WIF/deploy workflows or credentials, or any
  change where operator review and live CI validation are required first.
- **Private:** sensitive security findings stay in local
  `private-findings.md` and never appear in public PR or issue text.

## Good and rejected examples

Good:

- Add a `concurrency:` group with `cancel-in-progress: true` to a PR workflow
  that lacks one.
- Quote a `paths:` glob that starts with `*` so YAML parses it as a string.
- Replace a hardcoded Maestro `timeout: 60000` with the shared `TIMEOUT_LONG`
  value.
- Add a missing workspace package copy to the final runtime Dockerfile stage.

Rejected:

- Editing a deploy, release, staging, OpenBao, OIDC, or Tailscale WIF workflow.
- Adding `continue-on-error: true`, skipping a test suite, or removing an
  assertion or lint/security gate to save time.
- Adding `uses: actions/checkout@v4` instead of a full 40-character SHA.
- Proposing job sharding or cache architecture changes in a drive-by PR.
- Touching runtime source, package manifests, lockfiles, migrations, or real
  secret files.

## Implementation and checks

- Role module: `scripts/pr-bots/roles/ci_optimizer.py`.
- Unit tests: `scripts/pr-bots/test_ci_optimizer.py` cover protected
  OIDC/deploy-workflow blocking, SHA-pin enforcement, anti-pattern detection,
  gate weakening, path guardrails, YAML/actionlint validation, and PR-vs-issue
  routing.
- Pre-model gate: `prefilter` returns only workflow/Dockerfile/test-config files
  with deterministic findings (at most 8 candidates); clean slices skip without
  a model call. Context caps are 8,000 bytes per file and 32,000 bytes total;
  queue, usage, and budget controls are in
  [passive-queue.md](passive-queue.md).
- Requires the shared harness in `scripts/pr-bots/` and the org-wide PR-bot
  governance guidance (`podverse/org-shared` PR #165).
