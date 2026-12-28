# Code Cleaner

`code-cleaner` is a passive PR-authoring maintenance bot. It scans Podverse and
MetaBoost nextgen repositories for small, focused, zero-behavior-change cleanups
that make code easier for a human operator to read and maintain.

## Identity and routing

| Field | Podverse & org-wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-code-cleaner` | `metaboost-code-cleaner` |
| Element room | **Code Cleaner** in **Podverse bots** | **Code Cleaner** in **MetaBoost bots** |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`), reasoning `low`; [model policy](model-policy.md) | Same |
| PR cap | Max 3 open bot PRs per repo across roles; max 3 per role (site-configurable) | Same |
| PR posture | Ready-for-review PR only; never draft | Same |

MetaBoost repositories (`podverse/metaboost`, `podverse/metaboost-registry`)
route to the MetaBoost bots space; Podverse repositories route to the Podverse
bots space. Each profile has its own job directory and state, and both spaces
share the single Podverse PR-bot App credentials.

## What it proposes

High-confidence, behavior-preserving changes only:

- Extract genuinely duplicated helpers, constants, validation, or formatting into
  the right shared module/package while respecting architecture tier boundaries.
- Simplify verbose wrappers, deeply nested conditionals, redundant intermediate
  variables, and fragmented single-use helpers without changing behavior.
- Remove dead exports, unused imports/types, and redundant re-export aliases; fix
  import specifiers and module hygiene.
- Align existing repository conventions (shared styles, reusable UI components,
  i18n catalog usage, local time formatting, UI copy casing) where the change is
  unambiguous and behavior is unchanged.

## Strict non-goals and guardrails

- Never change business logic, API contracts, database queries or semantics,
  persistence behavior, or user-visible behavior.
- Never introduce performance regressions, speculative abstractions, or clever
  indirection; operator readability comes first.
- Never touch `.env*`, SOPS/secrets, keys/certificates, SQL migrations, package or
  lock manifests, OpenAPI specs, generated artifacts, snapshots, or deployment
  migration sources.
- Never create unrelated formatting churn or edit untouched files.
- Prefer a single-concern PR touching at most 8 files with low-complexity diffs.
  Larger line counts are allowed only when the diff is mechanical and trivial to
  review; otherwise open an issue.
- If a cleanup changes behavior, crosses package ownership, or depends on an
  operator design choice, open a deduped GitHub issue with options and open
  questions instead of a PR.
- Sensitive security or private findings stay in local `private-findings.md` and
  use the private decision path.

## Candidate selection and rotation

Each run uses the harness's isolated scratch clone and bounded context slice.
`select_candidates` filters out denied paths and prioritizes files that changed
recently, then files with higher duplication scores, before falling back to path
order. The harness state file rotates through repositories and directory slices so
the bot sweeps the inventory without repeatedly targeting the same files.

## PR vs issue routing

- **Ready-for-review PR:** the duplication or readability improvement is
  unambiguous, behavior is provably unchanged, the diff stays within the guardrail
  limits, and every configured deterministic check passes.
- **GitHub issue:** the bot sees a worthwhile cleanup but the direction, ownership,
  performance tradeoff, or scope is uncertain and needs the operator to choose.

## Good and rejected examples

Good:

- Extract the same three-line request-error formatter used by two route handlers
  into the existing shared helper module and update call sites.
- Remove an unused type import and a redundant re-export alias in a package.
- Replace a deeply nested conditional with early returns without changing returned
  values or side effects.

Rejected:

- Renaming a public response field or changing validation boundaries.
- Replacing a direct lookup with a new generic abstraction used only twice.
- Reformatting an entire file while fixing one import.
- Touching a SQL migration, `.env.example`, lockfile, or generated bundle.
- Bundling unrelated cleanups across five packages into one large PR.

## Implementation and checks

- Role module: `scripts/pr-bots/roles/code_cleaner.py`.
- Deterministic validator: `validate_patch` rejects denied paths, more than 8
  changed files, SQL schema/data changes, environment access changes, and
  network/API call changes.
- Tests cover candidate selection, guardrail rejection, and PR-vs-issue routing.
- Pre-model gate: `prefilter` has no deterministic detector and bounds each pass
  to at most 3 candidate files; an empty slice records `no-candidates` and skips
  without a model call. Context caps are 8,000 bytes per file and 32,000 bytes
  total; queue, usage, and budget controls are in
  [passive-queue.md](passive-queue.md).
- Requires the shared harness in `scripts/pr-bots/` and the org-wide PR-bot
  governance guidance.
