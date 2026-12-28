# Guidance Auditor

`guidance-auditor` is a passive PR-authoring maintenance bot. It audits AI/LLM
guidance files across Podverse organization nextgen repositories to keep agent
guidance concise, reliable, contradiction-free, and in sync with the actual
codebase.

## Identity and routing

| Field | Podverse & org-wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-guidance-auditor` | `metaboost-guidance-auditor` |
| Element room | **Guidance Auditor** in **Podverse bots** | **Guidance Auditor** in **MetaBoost bots** |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`), reasoning `low`; [model policy](model-policy.md) | Same |
| PR cap | Max 3 open bot PRs per repo across roles; max 3 per role (site-configurable) | Same |
| PR posture | Ready-for-review PR only; never draft | Same |

MetaBoost repositories (`podverse/metaboost`, `podverse/metaboost-registry`)
route to the MetaBoost bots space; Podverse repositories route to the Podverse
bots space. Each profile has its own job directory and state, and both spaces
share the single Podverse PR-bot App credentials.

## What it audits

- **Trimming bloat without losing reliability:** removes duplicated rules across
  `AGENTS.md`, skills, and rules, tightens verbose examples, and drops obsolete
  migration notes while keeping every invariant crisp and enforceable.
- **Contradictions and ambiguity:** detects conflicting instructions between
  `org-shared/llm/` and repo-local `AGENTS.md`/`.cursor/`, or between two skills
  (for example conflicting branch names, test commands, or workflow rules).
- **Stale references:** flags skills, rules, or prompts that reference
  renamed/deleted files, removed npm/yarn/pnpm/bun or Makefile scripts, or
  outdated paths and symbols.
- **Sync and linking hygiene:** checks org-shared symlink parity
  (`link-into-consumer.sh`), frontmatter validity (for example ABC skills keeping
  `disable-model-invocation: true` and `metadata.opencode/autoinvoke: false`), and
  `org-naming` compliance.
- **Forward-thinking new-repo coverage:** verifies newly added nextgen repos
  appear in `org-shared/docs/BRANCH-PROTECTION.md` and the passive-bot inventory.

## Audited guidance trees

The deterministic validator accepts guidance text only:

- `AGENTS.md` (including nested per-package instruction files), `CLAUDE.md`,
  `GEMINI.md`, and `.cursorrules`.
- Markdown/MDX/MDC files under `llm/`, `.agents/`, `.cursor/`, `.claude/`, and
  `docs/` (including `podverse/bots/docs/` and repo LLM docs).

Runtime source code, scripts, package/lock manifests, SQL migrations, `.env`
files, secrets, generated output, and `.llm/plans/` are refused by the shared
guardrails and the role validator.

## Reliability-preservation checklist

Before proposing a trim or rewrite, the bot verifies that the edit:

1. Keeps security, secret-handling, branch-protection, and commit-identity rules
   with protective wording intact.
2. Keeps required model/runtime facts (model name, routing, PR posture, PR cap,
   checkout isolation, and publish-layer boundaries) accurate.
3. Keeps frontmatter fields valid, including ABC skill auto-invocation safety
   flags.
4. Preserves every referenced path or script, or updates the reference to the
   actual existing path/target in the same PR.
5. Avoids removing context a future agent needs to act safely; wording may get
   shorter, but the invariant may not disappear.
6. Leaves consumer symlinks untouched and fixes shared guidance in
   `podverse/org-shared` first.

## Contradiction-resolution policy

- **Genuine contradictions go to a GitHub Issue, never a PR.** When two active
  rules conflict and it is unclear which behavior the operator wants to keep
  (for example two different branch names, test commands, or workflow rules),
  open a deduped issue with the conflicting citations, concrete options, and open
  questions.
- **Major skill-boundary restructuring goes to a GitHub Issue.** Splitting or
  merging skills, moving ownership between guidance trees, or changing the bot
  contract needs operator design input.
- **Unambiguous fixes go to a ready-for-review PR.** Clear duplicate removal,
  meaning-preserving trims, broken path/script fixes, and frontmatter fixes are
  PR candidates after deterministic checks pass.
- **Sensitive security findings use the private path.** Exploitable findings,
  secret exposure, or sensitive public-repo observations never appear in a public
  PR or issue.

## Deterministic pre-checks

The role module provides deterministic helpers used as evidence before model
patching:

- `check_stale_paths(repo_dir, paths)` resolves markdown links and backticked
  file paths against the repository, ignoring external URLs, repo-name
  references, and placeholders.
- `check_stale_scripts(repo_dir, paths)` cross-checks `npm`/`pnpm`/`bun`/`yarn`
  script references against the nearest `package.json` and `make` targets
  against the nearest `Makefile`.
- `check_stale_references(repo_dir, paths)` combines path and script findings.
- `check_skill_frontmatter(repo_dir, paths)` validates `SKILL.md` frontmatter and
  ABC skill safety flags (`disable-model-invocation: true`,
  `metadata.opencode/autoinvoke: false`).
- `check_guidance_symlinks(repo_dir)` reports broken symlinks in consumer
  guidance link directories.
- `find_security_invariant_violations(patch_text)` detects removed or weakened
  security, secret-handling, branch-protection, and commit-identity wording.
- `validate_patch(decision, changed_paths)` rejects disallowed paths, oversized
  diffs (more than 12 files), symlink mode changes, and weakened invariants.

## PR vs issue routing

- **Ready-for-review PR:** an unambiguous trim that preserves meaning, a broken
  path/script fix, a frontmatter fix, or clear duplicate removal; the diff stays
  within guardrails; and every configured deterministic check passes.
- **GitHub issue:** a genuine contradiction between two active rules where the
  operator's desired behavior is unclear, a major restructuring of skill
  boundaries, or any fix that would weaken a protected invariant.
- **Private finding:** sensitive security or secret-exposure details.

## Good and rejected examples

Good:

- Fix a skill that points to `scripts/removed-tool.sh` after the script was
  renamed to `scripts/current-tool.sh`.
- Remove a duplicated paragraph already stated identically in a rule file while
  keeping every security and branch-protection sentence intact.
- Restore `disable-model-invocation: true` and
  `metadata.opencode/autoinvoke: false` on an ABC skill.

Rejected:

- Deleting "Never commit secrets" while tightening prose.
- Dropping "Protected branches stay enforced by GitHub Rulesets" or the commit
  identity rules.
- Editing consumer `.agents/skills/` symlinks directly instead of the shared
  source in `org-shared/llm/`.
- Guessing which of two conflicting test commands the operator wants; open an
  issue instead.
- Touching `.llm/plans/` files belonging to active worktrees or draft PRs.

## Implementation and checks

- Role module: `scripts/pr-bots/roles/guidance_auditor.py`.
- Tests cover stale path and script detection, contradiction routing to Issue,
  ABC skill frontmatter, symlink reporting, and protection of security
  invariants.
- Pre-model gate: `prefilter` returns only guidance files with stale-reference,
  frontmatter, or broken-symlink findings (at most 8 candidates); clean slices
  skip without a model call. Context caps are 8,000 bytes per file and 32,000
  bytes total; queue, usage, and budget controls are in
  [passive-queue.md](passive-queue.md).
- Requires the shared harness in `scripts/pr-bots/` and the merged
  `podverse/org-shared` governance guidance (PR #165).
