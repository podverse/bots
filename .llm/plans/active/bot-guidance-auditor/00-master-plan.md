# LLM & Guidance Auditor Bot Plan (`guidance-auditor`)

## Goal

Passively audit AI/LLM guidance files across Podverse organization nextgen repositories (`AGENTS.md`, `org-shared/llm/`, `.agents/skills/`, `.cursor/`, `podverse/bots/docs/`, and repo LLM docs) to keep agent guidance concise, reliable, contradiction-free, and in sync with the actual codebase.

## Identity & Routing

| Field | Podverse & Org-Wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-guidance-auditor` | `metaboost-guidance-auditor` |
| Element room | **Guidance Auditor** (in **Podverse bots** space) | **Guidance Auditor** (in **MetaBoost bots** space) |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) |
| PR cap | Max 3 open PRs per repo | Max 3 open PRs per repo |
| PR posture | Ready-for-review PR only (never draft) | Ready-for-review PR only (never draft) |

## What It Audits

- **Trimming bloat without losing reliability:** Identifies duplicated rules across `AGENTS.md`, skills, and rules, verbose examples that can be tightened, or obsolete migration notes—reducing context token overhead while keeping every invariant crisp and enforceable.
- **Contradictions & ambiguity:** Detects conflicting instructions between `org-shared/llm/` and repo-local `AGENTS.md` / `.cursor/`, or between two skills (e.g., conflicting branch names, test commands, or workflow rules).
- **Stale references:** Flags skills, rules, or prompts pointing to renamed/deleted files, removed npm/make scripts, or outdated paths/symbols.
- **Sync & linking hygiene:** Checks `org-shared` symlink parity (`link-into-consumer.sh`), frontmatter validity (e.g., ABC skills keeping `disable-model-invocation: true` and `metadata.opencode/autoinvoke: false`), and `org-naming` compliance.
- **Forward-thinking new-repo coverage:** Verifies newly added nextgen repos appear in `org-shared/docs/BRANCH-PROTECTION.md` and the passive-bot inventory.

## PR vs Issue Routing

- **Open Ready-for-Review PR:** Unambiguous trims that preserve meaning, broken path/script fixes, frontmatter fixes, or clear duplicate removal—verified by `org-shared` llm tests (`link-into-consumer.sh`, `check-submodule.sh`, etc.) and repo linters.
- **Open GitHub Issue (instead of PR):** Genuine contradiction between two active rules where it is unclear which behavior the operator wants to keep, or a major restructuring of skill boundaries.

## Strict Guardrails

- Never weaken security, secret-handling, branch-protection, or commit-identity rules when trimming prose.
- Never edit consumer symlinks directly in a way that diverges from `org-shared/llm/`; fix shared guidance in `podverse/org-shared` first.
- Never touch `.llm/plans/` files belonging to active worktrees/draft PRs.

## Deliverables (Implementation Phase)

1. `docs/guidance-auditor.md` — audit criteria, reliability-preservation checklist, and contradiction-resolution policy.
2. `scripts/pr-bots/roles/guidance_auditor.py` — scans guidance trees, cross-checks referenced file paths and package/Makefile scripts, and enforces safety-rule preservation checks.
3. Unit tests covering stale-path detection, contradiction routing to Issue, and protection of security invariants.
4. Dependencies: requires `pr-bot-harness` and `podverse/org-shared` PR #165.
