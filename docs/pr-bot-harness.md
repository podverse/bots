# Shared PR-bot harness

This repository has two bot classes:

- **Read-only triage and observer bots** read alerts, logs, and repositories. Their
  checkouts on the computer that runs bots stay read-only, and they never push
  branches or open pull requests.
- **Passive PR-authoring maintenance bots** (`code-cleaner`, `security-scanner`,
  `guidance-auditor`, `docs-sync`, `ci-optimizer`, `dep-hygiene`, `test-gaps`,
  `architecture-drift`)
  scan repositories on a schedule and publish small, focused changes through the
  deterministic harness in this document. They use isolated scratch clones,
  never touch read-only checkouts, never open draft PRs, and never merge.

Both classes follow `AGENTS.md`: repository checkouts on a bot computer are
read-only, runtime state stays outside this repository, and model output is data
until deterministic scripts validate it.

## Model and identity

All passive PR bots use **DeepSeek V4.1 Flash 1214**
(`opencode-go/deepseek-v4.1-flash`) through Hermes Agent with the explicit
reasoning level pinned per role in [model-policy.md](model-policy.md), following
`hermes-one-job`: one Hermes profile, one Element room, and one job directory per
role and Element space. `docs-sync`, `guidance-auditor`, and `code-cleaner` use
reasoning `low`; `dep-hygiene`, `ci-optimizer`, `test-gaps`,
`security-scanner`, and `architecture-drift` use reasoning `high`.

Each run calls the shared model preflight for the active profile and role before
cloning or calling the model. The guard fails closed with a safe `SKIP_MODEL`
result (exit 0) and stores only the safe reason in state when the profile, role
selection, live Go catalog, reasoning support, or Go usage is refused. No
provider request is made after a refusal, and no credential or header value is
printed or stored.

| Role | Profile (both spaces) | Element room title | Job directory |
| --- | --- | --- | --- |
| `code-cleaner` | `podverse-code-cleaner` / `metaboost-code-cleaner` | Code Cleaner | `~/.hermes/jobs/<profile>/` |
| `security-scanner` | `podverse-security-scanner` / `metaboost-security-scanner` | Security Scanner | `~/.hermes/jobs/<profile>/` |
| `guidance-auditor` | `podverse-guidance-auditor` / `metaboost-guidance-auditor` | Guidance Auditor | `~/.hermes/jobs/<profile>/` |
| `docs-sync` | `podverse-docs-sync` / `metaboost-docs-sync` | Docs Sync | `~/.hermes/jobs/<profile>/` |
| `ci-optimizer` | `podverse-ci-optimizer` / `metaboost-ci-optimizer` | CI Optimizer | `~/.hermes/jobs/<profile>/` |
| `dep-hygiene` | `podverse-dep-hygiene` / `metaboost-dep-hygiene` | Dep Hygiene | `~/.hermes/jobs/<profile>/` |
| `test-gaps` | `podverse-test-gaps` / `metaboost-test-gaps` | Test Gaps | `~/.hermes/jobs/<profile>/` |
| `architecture-drift` | `podverse-architecture-drift` / `metaboost-architecture-drift` | Architecture Drift | `~/.hermes/jobs/<profile>/` |

The production profile prefix and room assignment are derived from the site
entry's `space` field:

- **MetaBoost bots** space (`metaboost-*` profiles): `podverse/metaboost`,
  `podverse/metaboost-registry`.
- **Podverse bots** space (`podverse-*` profiles): `podverse/podverse`,
  `podverse/org-shared`, `podverse/bots`, `podverse/partytime`,
  `podverse/renovate-config`, `podverse/k.podcastdj.com`, and
  `podverse/pv-nixos-flake`. Every repository still needs server-side branch
  protection before any PR output; private GitHub Free repositories cannot have
  rulesets and fail the runtime protection check until the organization plan or
  repository visibility changes.

An error or result while a job runs stays in that role's room. Security notices
for an app and setup problems broader than one job go to that app's **General**
room. A sensitive finding alert is redacted in the role room and cross-notified
to the app's General room; it never includes the finding text.

## Site file

[docs/pr-bot-site.example.json](pr-bot-site.example.json) shows the shape. Copy it
outside this repository to the operator's computer and fill in each repository's
real deterministic check commands. A site file inside any checkout is refused.

Each repository entry requires:

| Field | Meaning |
| --- | --- |
| `repo` | `owner/name` in the organization inventory |
| `space` | `podverse` or `metaboost`; validated against the routing list |
| `default_branch` | Branch the bot clones and targets for PRs |
| `public` | Boolean public/private flag; private repositories still require verified server-side branch protection |
| `checks` | Non-empty ordered list of deterministic verification commands |
| `exclude_paths` | Optional extra path patterns this repo forbids |
| `max_open_prs` | Optional repository-wide open bot PR cap; default `3`, integer `1`–`20` |
| `max_open_prs_per_role` | Optional per-role open bot PR cap; default `3`, integer `1`–`20` |

`model` is optional; when present it must be an approved model from
[model-policy.md](model-policy.md) such as
`opencode-go/deepseek-v4.1-flash`. The role's model and reasoning are fixed by
the policy and passed explicitly to Hermes. A missing check list, duplicate
repo, invalid branch, a repo outside the inventory, a repo routed to the wrong
space, a non-approved model, or a cap that is a boolean, non-integer, or outside
`1`–`20` is refused.

## Isolation and path guardrails

Every run clones an isolated scratch clone under the profile's job directory
(`~/.hermes/jobs/<profile>/scratch/<repo>`) outside every checkout, and deletes
it after the run. The harness never writes to the read-only triage or product
checkouts.

After a role's `prefilter`, an optional `collect_evidence` hook can add bounded
deterministic evidence from network read-only history (for example recent merged
PR metadata for `architecture-drift`) before context extraction. The hook never
publishes and failures are safe refusals.

The shared guardrails always refuse `.env*`, private keys and certificates,
SOPS/secret directories, SQL migrations, runtime state files
(`state.json`, `site.json`, `decision(s).json`, `private-findings.md`,
`handoffs.md`), `.git`, and `.llm`. Lockfiles are refused for every role except
`dep-hygiene`. A site entry can add more `exclude_paths`.

## Passive queue and token controls

Scheduled passive jobs run through the shared single-flight queue documented in
[passive-queue.md](passive-queue.md). PR bots use key
`podverse-<role>` / `metaboost-<role>`, priority 1, and a 300 s max wait; triage
and CI triage use their app keys, priority 0, and a 120 s max wait. Queue skips
(coalesced, full, timeout, expiry), usage/budget ceilings, and model-policy
usage refusals exit 0 quietly and record only safe audit reasons or local state
fields, never command output or secrets. Dry-runs do not touch queue state or
call the model. A missing `PASSIVE_QUEUE_SCRIPT` fails closed before any clone
or model request.

Before a clone or model request, the shared model policy guard checks the
profile, live OpenCode Go model catalog, and Go usage ceilings (rolling < 50%,
weekly < 75%, monthly < 85%). Immediately before each provider attempt the
runner atomically reserves one slot in the shared local model-call budget
(default 4/hour, 40/day across all passive profiles). Blocked checks return
exit 0 with no model call; PR-bot skips record a safe `last_model_skip` or
`last_skip` object in `state.json` (`at`, `repo`, `role`, `reason`).

After the scratch clone and slice selection, the runner calls the role's optional
`prefilter(repo_dir, files)` hook before extracting context or asking the model.
Only candidate paths returned by the hook are read into context, plus bounded
deterministic evidence; an empty candidate list advances rotation, records
`no-candidates`, and returns `SKIP_NO_CANDIDATES` with exit 0 without a model
call or budget charge. Context caps are 8,000 bytes per file and 32,000 bytes
total. Role candidate limits are explicit: `code-cleaner` and `test-gaps` cap
at three files when there is no history; deterministic roles use their finding
hooks (`docs-sync`, `guidance-auditor`, `ci-optimizer`, `security-scanner`,
`dep-hygiene`).

## Deterministic verification gate

Before any clone, model call, push, or PR, the runner:

1. Validates the site and state paths are outside the repository.
2. Mints an installation token and checks the repository-wide and per-role
   open-bot-PR caps before cloning or calling the model. At either cap the run
   is a quiet `SKIP_CAP` (exit 0): no clone, no model call, no failure record,
   no room error, `last_skip` is recorded, and repository rotation advances to
   the next repository.
3. After validating a model `pr` decision, and before applying the patch or
   running checks, confirms the `bot/<role>/<slug>` branch does not already
   exist remotely. An existing branch is a quiet `SKIP_BRANCH_EXISTS` (exit 0):
   no patch apply, verification, push, or label mutation; `last_skip` is
   recorded and rotation advances.
4. Applies the model's patch, then validates every changed path against the
   guardrails and optional role validator.
5. Scans the PR title and body with the shared redaction scanner.
6. Runs every configured check command in order inside the scratch clone with a
   bounded timeout.
7. In the publish layer, rechecks the caps and remote branch, ensures the PR
   labels exist, pushes the branch, opens the ready PR, and applies the labels.

Any nonzero exit, timeout, missing command, redaction hit, or invalid path aborts
the run. No branch is pushed and no PR is opened. The failure is recorded in the
local state file's `last_failure` field (role, repo, stage, check index, exit
code) without storing secret output. Cap and existing-branch skips are quiet
skips recorded in `last_skip`, not failures. The gate is fail-closed and has no
model repair retry.

Run the dry-run mode to validate the site, routing, and profile without network
access or state changes:

```bash
python3 scripts/pr-bots/pr_bot_run.py \
  --site /path/outside/repo/site.json \
  --state /path/outside/repo/state.json \
  --role code-cleaner \
  --repo podverse/podverse \
  --dry-run
```

## Redaction and privacy

`pr_bot_common.py` centralizes the public-text scanner used by `publish_pr.py`
and `publish_issue.py`. It refuses secret-shaped text using the existing publish
patterns (GitHub tokens, personal access tokens, Tailscale keys, JWTs, private
key headers, URL credentials, password/secret/token assignments, bearer tokens,
ntfy topics, tailnet names, private IPs, and emails) and optionally runs
`gitleaks` when installed. A match fails closed, reports only the pattern name,
and never echoes the matched value. The scanner covers PR titles and bodies,
issue titles and bodies, issue comments, and role summaries.

Sensitive security findings stay off public PRs and issues. The runner appends
full details to `private-findings.md` in the profile's job directory (mode 600,
outside the repository) and emits only a redacted count/fingerprint/classification
summary. The model never receives credentials and never runs `git push` or `gh`.

## Throttling, rotation, and deduplication

- **Labels:** every bot PR carries `pr-bot` and `pr-bot:<role>` (for example
  `pr-bot:code-cleaner`). `architecture-drift` publishes diagram PRs on
  `bot/docs/<slug>` with `pr-bot` and `pr-bot:docs` labels; cap counting maps
  that branch/label pair back to the architecture-drift role. Label names are
  public and contain no machine, token, or secret data.
- **Open PR caps:** by default at most **3 open bot PRs per repository across
  all roles** and **3 per bot role per repository**. A site entry can override
  each cap with `max_open_prs` and `max_open_prs_per_role` (both default `3`,
  range `1`–`20`). Count an open PR by label or branch prefix:
  - repository-wide: label `pr-bot` or a head branch matching a validated
    `bot/<role>/<slug>` branch;
  - per-role: label `pr-bot:<role>` or a head branch starting `bot/<role>/`.
  A PR matching both label and branch is counted once. Unrelated PRs are ignored
  even if the shared App authored them, and pre-label bot PRs still count
  through the branch prefix fallback.
- **At cap:** the pre-model cap check is a quiet `SKIP_CAP` (exit 0) before
  cloning or calling the model, with no failure record and no room error. It
  advances repository rotation so other repositories are still scanned and
  records safe `{at, repo, role, reason}` in the state file's `last_skip` field
  without touching `last_failure`. The publish layer rechecks both caps with
  the site overrides before push/create or label mutation; a cap race maps to
  the same quiet `SKIP_CAP`.
- **Existing remote branch:** after a model `pr` decision is validated and
  before applying the patch or running verification, an existing
  `bot/<role>/<slug>` returns quiet `SKIP_BRANCH_EXISTS` (exit 0), advances
  rotation, records `last_skip`, and does not push or run checks. The publish
  layer keeps the branch-exists check as defense in depth.
- **Rotation cursor:** `state.json` outside the repository tracks the next
  repository and directory slice so each role sweeps the whole inventory over
  time. `pr_bot_run.py` advances the cursor after a completed pass; a cap skip
  advances to the next repository with `slice=0`.
- **Fingerprint cooldowns:** issue decisions record a fingerprint keyed by repo,
  role, and stable fingerprint to suppress immediate duplicates; existing issues
  are also checked through the GitHub issue search using a hidden marker.
- **Locking/dedupe:** the publish layer checks for an existing open issue with the
  same marker, comments instead of duplicating when new information is provided,
  and never reopens a closed issue. A closed fingerprint reports
  `EXISTING_CLOSED`.

## GitHub App publish layer

There is one private GitHub App for the Podverse organization:

- **Podverse PR-bot App**, owned by `podverse`, set to **Only on this account**,
  and installed only on the `podverse` organization repository inventory.

Both the Podverse bots and MetaBoost bots Element spaces use this one App and
credential set. The App has minimum permissions: **Contents: read/write**,
**Pull requests: read/write**, **Issues: read/write**, and **Metadata: read**.
Protected branches (`main`, `develop`, `staging`, default branches) remain
enforced by GitHub Rulesets; bots only push branches named
`bot/<role>/<slug>` (lowercase kebab slug), never force-push, and never merge.
Before enrolling a repository, verify its active rulesets cover every protected
branch and the default branch with `deletion`, `non_fast_forward`, and
`pull_request` requiring at least one approving review, and confirm the PR-bot
App is not a bypass actor. A GitHub App with Contents and Pull requests write
cannot be limited to branch prefixes by permission alone; without rulesets the
App could push to the protected branch or merge its own PR. Before every push
and PR, the harness calls GitHub's branch-rules endpoint for the base branch and
refuses if `deletion`, `non_fast_forward`, or `pull_request` is missing, if no
approving review is required, or if the ruleset reports the App can bypass it.
Private GitHub Free repositories cannot have rulesets or classic branch
protection; keep them enrolled only after the organization plan allows
rulesets (or the repository becomes public and protected), until then their PR
output fails closed.

Credentials stay on the operator's computer and in OpenBao under the
operator-configured path (for example `secret/bots/<runner>`):

- `podverse-pr-bot_env`
- `podverse-pr-bot_github_app_pem`

The env value holds only configuration such as `PR_BOT_APP_ID` and
`PR_BOT_INSTALLATION_ID`; the private key is stored separately in the
`*_github_app_pem` key. Set `PR_BOT_OPENBAO_PATH` to the operator's path when it
differs from the default `secret/bots/runner`. Scripts resolve credentials from
the profile environment first (generic `PR_BOT_*` or `PODVERSE_PR_BOT_*`), then
fall back to `bao kv get` on the OpenBao path. They mint a short-lived GitHub App
JWT and a `ghs_` installation token, refuse personal tokens, keep the token out
of argv, and never print or commit it. OpenBao credential loading is required
for completion; local mode-600 key files and `PR_BOT_APP_KEY_FILE` are
transition fallback only until it is verified.

Publishing behavior:

- `publish_pr.py` composes a ready-for-review PR body with the explanation and
  passed checks, rechecks the caps and remote branch, ensures the `pr-bot` and
  `pr-bot:<role>` labels exist on the repository (creating missing labels with
  safe color and description, and re-reading to handle an already-exists race),
  pushes the bot branch over HTTPS with the installation token, opens a
  **ready** PR (`draft: false`), and applies both labels to the new PR. Label
  failures before push/create fail closed. If label application fails after the
  PR is created, the error reports only the PR URL and safe reason, never the
  token or raw API error body; branch-prefix counting still protects the cap.
  The publish layer refuses secret-shaped or empty text.
- Every repository using PR bots needs the labels `pr-bot` and `pr-bot:<role>`
  for each enabled role. The shared App needs **Issues: write** to create and
  apply labels. The publish layer auto-creates missing labels as a convenience;
  operators may also create them manually during onboarding.
- `publish_issue.py` opens a deduped issue with a hidden
  `<!-- pr-bot: <role> fingerprint: <fingerprint> -->` marker or comments on an
  existing open issue. Uncertain or operator-preference findings go to issues;
  sensitive findings stay private.
- The model never opens PRs or issues directly and never holds the App key.
For the hardened per-profile container split, the deterministic publisher runs
on the host through `containers/bin/publisher-run` with a per-profile OpenBao
path while model calls run in the profile's bot container through
`containers/bin/model-hermes`; see [bot-containers.md](bot-containers.md).

## Role plugins

Individual bot plans add role modules under `scripts/pr-bots/roles/`. A role
module exports a `PROMPT` string (or `build_prompt(repo=..., role=...)`) and may
export `validate_patch(decision, changed_paths, repo=None)` to reject
role-specific diffs; the runner passes the repository when the function accepts
a `repo` keyword. The runner loads
`scripts/pr-bots/roles/<role_with_underscores>.py`, asks the Hermes profile
model for one JSON decision, and dispatches only `pr`, `issue`, `private`, or
`skip` actions.

## Operator setup checklist

1. Create the single private **Podverse PR-bot** GitHub App under the `podverse`
   organization with the permissions above (including **Issues: write** for PR
   labels), set **Only on this account**, and install it on the `podverse/*`
   inventory repositories after their branch rulesets are verified. Ensure the
   repository labels `pr-bot` and `pr-bot:<role>` exist, either by creating them
   during onboarding or letting the publish layer create them. Confirm the
   repo-wide default cap of 3 open bot PRs per repository; override per
   repository with `max_open_prs` and `max_open_prs_per_role` in the site file if
   the operator chooses different limits.
2. Credential loading from OpenBao is required. Store its env/key in OpenBao
   under the operator-configured path (default `secret/bots/runner`) under the
   two keys above; verify `bao status` and that profiles load credential names
   without printing values. Use local mode-600 key files and
   `PR_BOT_APP_KEY_FILE` only as a transition fallback until OpenBao is live and
   verified; remove `PR_BOT_APP_KEY_FILE` from the profile environment once
   OpenBao credential loading is verified.
3. Create the Element spaces and rooms from the mapping table, with each room
   assigned to its own Hermes profile and job directory. Both spaces share the
   one Podverse PR-bot App credential. Use [Bot room setup](bot-rooms.md) and the
   per-space `scripts/sync-podverse-rooms.py` / `sync-metaboost-rooms.py` scripts
   to reconcile the Podverse and MetaBoost rooms, descriptions, avatars, spaces,
   and profile routes. Personal rooms are separate. Normalize every PR-bot
   profile to the current Go endpoint, standard model, and supported reasoning:
   `model.provider: opencode-go`, `model.default: deepseek-v4.1-flash`,
   `model.base_url: https://opencode.ai/inference/go/v1`,
   `agent.reasoning_effort: low`, and empty provider fallbacks. Scheduled jobs
   override model and reasoning per role. Disable CLI toolsets on every PR-bot
   profile so the decision model cannot call tools:
   `hermes -p <profile> config set platform_toolsets.cli '[]'`. Verify with
   `hermes -p <profile> tools list` that every CLI tool is disabled. In the
   OpenCode Go console, turn **Extra Usage / Use balance** off and confirm the
   active subscription covers the approved models. Verify credential names load
   without printing values, and run the guard command from
   [model-policy.md](model-policy.md) for each profile and role.
4. Copy the site example outside the repository, fill in real check commands,
   and place state/private findings beside the job directory on the operator
   computer.
5. Install the shared queue per [Passive queue and token budgets](passive-queue.md):
   copy `scripts/passive-queue/queue.py` to `~/.hermes/passive-queue/queue.py`
   and add only the `PASSIVE_QUEUE_SCRIPT` path pointer to each included profile
   `.env`. Verify two concurrent manual triggers run strictly one after the
   other and record quiet queue skips correctly.
6. Wire the schedule/profile scripts, run the harness dry-run against
   `podverse/podverse` and `podverse/metaboost`, then run a first live pass and
   verify redaction, repo-wide and per-role caps, labels, quiet cap skips, and
   clean scratch cleanup.
7. Add PR-bot schedules only after #42, #43, and #45 are complete. Start with
   `podverse-code-cleaner` and `podverse-docs-sync` only every 4 hours at
   staggered minute offsets, and observe queue and usage for 48 hours before
   enabling another role.
8. For a newly added nextgen repository, add it to
   `org-shared/docs/BRANCH-PROTECTION.md`, install the Podverse PR-bot App on the
   new `podverse` repository, and add the matching site inventory entry with the
   correct space routing. Do not enroll repositories outside the `podverse`
   organization or archived/legacy v4 repositories.

## Tests

Run the shared model guard, shared and role unit tests, plus the public-repo
guard:

```bash
python3 scripts/model-policy/test_model_policy.py
python3 scripts/model-policy/model_policy.py --profile podverse-code-cleaner --role code-cleaner
python3 scripts/pr-bots/test_pr_bot_common.py
python3 scripts/pr-bots/test_pr_bot_run.py
python3 scripts/pr-bots/test_publish_pr.py
python3 scripts/pr-bots/test_publish_issue.py
python3 scripts/pr-bots/test_code_cleaner.py
python3 scripts/pr-bots/test_docs_sync.py
python3 scripts/pr-bots/test_security_scanner.py
python3 scripts/pr-bots/test_guidance_auditor.py
python3 scripts/pr-bots/test_ci_optimizer.py
python3 scripts/pr-bots/test_dep_hygiene.py
python3 scripts/pr-bots/test_test_gaps.py
python3 scripts/pr-bots/test_architecture_drift.py
python3 scripts/passive-queue/test_queue.py
python3 scripts/test_triage_digest.py
python3 scripts/test_test_triage_sweep.py
bash scripts/check-public.sh
```
