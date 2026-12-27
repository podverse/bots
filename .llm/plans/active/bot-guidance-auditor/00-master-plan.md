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
- Edit guidance files only; never edit application source, CI workflows, lockfiles, or runtime state.
- Never shorten or remove security, secret, branch-protection, or commit-identity rules. Route any security-adjacent semantic change to an Issue or private escalation.
- Shared `org-shared/llm/` changes go upstream to `podverse/org-shared` first.

## Deliverables (Implementation Phase)

1. `docs/guidance-auditor.md` — audit criteria, reliability-preservation checklist, and contradiction-resolution policy.
2. `scripts/pr-bots/roles/guidance_auditor.py` — scans guidance trees, cross-checks referenced file paths and package/Makefile scripts, and enforces safety-rule preservation checks.
3. Unit tests covering stale-path detection, contradiction routing to Issue, and protection of security invariants.
4. Dependencies: requires `pr-bot-harness` and `podverse/org-shared` PR #165.

## Approved Operator Decisions

- **Plan scope:** Approved as written. Audit all listed Podverse/org-wide and MetaBoost guidance surfaces; open ready-for-review PRs for unambiguous trims, stale reference/path fixes, frontmatter fixes, and sync/duplicate removal; open GitHub Issues for contradictions or major skill-boundary restructuring.
- **Guardrails:** Approved as written plus the guidance-only edit boundary and security-adjacent change routing in **Strict Guardrails**.
- **Element room/profile mapping:** Approved as written. Per-space jobs `podverse-guidance-auditor` (Podverse bots space room **Guidance Auditor**) and `metaboost-guidance-auditor` (MetaBoost bots space room **Guidance Auditor**); same model, max 3 open PRs per repo, and ready-for-review PR posture in both spaces; no separate Org bots space.
- **`pr-bot-harness` prerequisite:** Recorded initially as a blocker; satisfied when the shared harness landed in `podverse/bots` PR #21 and the plan-only PR #12 was closed.

## Handoff

- **Done:** Recorded the guidance-auditor plan on PR #15; resolved plan scope, guardrails, and Element room/profile mapping decisions. Shared governance and harness landed in `podverse/org-shared` #165, `podverse/podverse` #1179, `podverse/metaboost` #233, `podverse/bots` #21 and #20. Implemented and merged the guidance-auditor role in https://github.com/podverse/bots/pull/27 (`f5c9672`) with `docs/guidance-auditor.md`, `scripts/pr-bots/roles/guidance_auditor.py`, and `scripts/pr-bots/test_guidance_auditor.py`; role tests and `scripts/check-public.sh` passed.
- **Next agent work:** None for guidance-auditor implementation. This plan-only draft PR #15 stays draft and unmerged; it was closed with a comment linking implementation PR #27.
- **Operator decisions:** Resolved; none open.
- **Operator actions:** Provision the Podverse and MetaBoost GitHub Apps and installations, store their keys in OpenBao under `secret/bots/air`, create the Element rooms and Hermes profiles/job directories for `podverse-guidance-auditor` and `metaboost-guidance-auditor`, place the real site inventory and state/private-findings files outside the repository, run the real dry-runs, and run a first live pass verifying redaction, PR cap, and scratch cleanup.
- **Open questions and blockers:** None.
