# Test Gaps

`test-gaps` is a passive PR-authoring maintenance bot. It inspects recently
merged modules and critical business logic across Podverse organization nextgen
repositories for missing high-value unit tests, then opens small, **test-only**
ready-for-review pull requests. It never modifies production code.

## Identity and routing

| Field | Podverse & org-wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-test-gaps` | `metaboost-test-gaps` |
| Element room | **Test Gaps** in **Podverse bots** | **Test Gaps** in **MetaBoost bots** |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`), reasoning `high`; [model policy](model-policy.md) | Same |
| PR cap | Max 3 open bot PRs per repo across roles; max 3 per role (site-configurable) | Same |
| PR posture | Ready-for-review PR only; never draft | Same |

MetaBoost repositories (`podverse/metaboost`, `podverse/metaboost-registry`)
route to the MetaBoost bots space; Podverse repositories route to the Podverse
bots space. Each profile has its own job directory and state, and both spaces
share the single Podverse PR-bot App credentials.

## What it targets

Following `unit-test-priority-confident`, `unit-test-design-no-overgranularity`,
`unit-test-new-code-gate`, and `unit-tests-security-authz-template`:

- **Auth, permission, and entitlement logic:** missing allow/deny boundary tests
  for JWT/session helpers, membership or expiry gates, and role checks.
- **Core business helpers and parsers:** untested error paths, boundary inputs,
  timezone/date edge cases (`time-format-local`), URL-state helpers, and
  redaction/sanitization functions.
- **Recent changes without accompanying tests:** recently merged commits on the
  default branch that add non-trivial logic modules lacking unit coverage.

## Test-only policy

- **Test files ONLY.** A PR may add or update test files and test support files;
  it may never modify production source, configuration, manifests, migrations,
  documentation, or generated output.
- The deterministic validator rejects every changed path that is not a test path,
  including mixed diffs that pair a test file with a production file.
- If writing a test exposes a real bug in production code, the bot does **not**
  patch production code. It escalates through the bug-discovery flow below.
- Never commit secrets, runtime state, private findings, credentials, or
  machine-specific hosts, paths, or values.

Test paths are recognized by standard test directories (`test`, `tests`,
`__tests__`, `spec`, `specs`) and test file naming conventions such as
`test_*.py`, `*_test.py`, `*_test.go`, and `*.test.*` / `*.spec.*` for JS/TS.

## Quality rubric: confident vs overgranular

Good tests are confident, behavior-focused, and readable by an operator:

- Assert public behavior and documented contracts: authorization allow/deny
  outcomes, validation errors, boundary inputs, expiry edges, parser outputs,
  redaction results, and return shapes.
- Use small fixtures with explicit inputs and expected outcomes.
- Prefer one clear behavior per test with descriptive names.
- Keep tests fast and deterministic: pass twice in a row (double-run flake check),
  stay within the default 10 second `test-timeout-budget`, and use zero network
  or external service access.

Rejected tests are overgranular or brittle:

- Asserting private implementation details, call order inside internals, trivial
  getters, or exact log wording that is not a contract.
- Mocking every dependency until the test only asserts the mocks were called
  (tautological tests).
- Large snapshot dumps, timing sleeps, real network/API/database access, or
  environment-dependent expectations.
- Bundling unrelated test files or rewriting existing tests without a clear gap.

## Good and rejected examples

Good:

- Add allow/deny boundary tests for an expired membership or session token.
- Add parser tests for malformed input, empty input, and timezone boundary cases.
- Add redaction tests proving secret-shaped values are removed from public text.

Rejected:

- Patch production validation to make a new test pass.
- Add a test that asserts a private helper's exact internal call sequence.
- Add a flaky timer test that needs a real network call or sleeps for seconds.
- Combine tests for five unrelated modules into one oversized PR.

## Candidate selection and rotation

Each run uses the harness's isolated scratch clone and bounded context slice.
`select_candidates` filters out test files, denied paths, docs, and configuration,
then prioritizes recently changed production source modules, followed by modules
with the lowest coverage score (unknown coverage sorts as uncovered), then path
order. The harness state file rotates through repositories and directory slices
so the bot sweeps the inventory without repeatedly targeting the same modules.

## Deterministic pre-checks and flake check

- `is_test_path` and `validate_patch` enforce the strict test-only diff filter,
  reject empty or oversized diffs (at most 8 files), and refuse any non-test path.
- `run_flake_check(repo_dir, command, timeout=10)` executes the targeted test
  command twice and fails closed if either run exits nonzero or exceeds the
  10 second default timeout budget. Every added test must pass both runs.
- The shared verification gate also scans public PR text and runs the configured
  repository checks (lint, type-check, targeted unit tests) before any push.

## Bug-discovery escalation flow

When writing a test reveals a problem:

1. **Do not patch production code.** Revert any production edit; keep only tests
   if they express the intended behavior, or skip the PR if they cannot pass.
2. **Security-sensitive or private bug:** use the private decision path. Full
   details stay in local `private-findings.md` and only a redacted classification
   summary is shown.
3. **Genuine non-sensitive production bug:** open a deduped GitHub issue with the
   failing scenario, expected vs actual behavior, and a minimal reproduction case
   or proposed test. Never include secrets or private data.
4. **Ambiguous expected behavior or module needs refactoring for testability:**
   open a deduped GitHub issue with concrete options and open questions instead
   of guessing.
5. **High-confidence test-only gap with all checks and the double-run flake check
   passing:** open a ready-for-review PR.

## PR vs issue routing

- **Ready-for-review PR:** clean, focused test-only change covering clear
  behavioral/authz/edge-case gaps where tests pass twice plus lint and
  type-check, and the diff touches only test paths.
- **GitHub issue:** test authoring reveals a genuine production bug, ambiguous
  expected behavior, or a module that needs refactoring for testability before
  meaningful unit tests can be added.
- **Private:** security-sensitive bug or private finding.
- **Skip:** no meaningful coverage gap or low confidence.

## Implementation and checks

- Role module: `scripts/pr-bots/roles/test_gaps.py`.
- Unit tests: `scripts/pr-bots/test_test_gaps.py` cover candidate selection,
  non-test-path rejection, flake-check enforcement, and bug-to-Issue escalation.
- Pre-model gate: `prefilter` uses `select_candidates` with available recent or
  coverage data and bounds a pass with no history to at most 3 candidate files
  (at most 5 with history); clean slices skip without a model call. Context caps
  are 8,000 bytes per file and 32,000 bytes total; queue, usage, and budget
  controls are in [passive-queue.md](passive-queue.md).
- Requires the shared harness in `scripts/pr-bots/` and the org-wide PR-bot
  governance guidance from `podverse/org-shared`.
- Operator-only follow-up: provision the Element rooms and Hermes profiles,
  GitHub App credentials, site/state files, and run the dry-run/live pass per
  `docs/pr-bot-harness.md`.
