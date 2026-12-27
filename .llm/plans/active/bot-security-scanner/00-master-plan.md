# Security & Risk Scanner Bot Plan (`security-scanner`)

## Goal

Passively scan Podverse organization nextgen repositories for significant security vulnerabilities, privacy regressions, and high-risk operational bugs, escalating sensitive findings privately and opening small, focused ready-for-review PRs only for safe, non-sensitive hardening fixes.

## Identity & Routing

| Field | Podverse & Org-Wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-security-scanner` | `metaboost-security-scanner` |
| Element room | **Security Scanner** (in **Podverse bots** space) | **Security Scanner** (in **MetaBoost bots** space) |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`) |
| PR cap | Max 3 open PRs per repo | Max 3 open PRs per repo |
| PR posture | Ready-for-review PR only for safe hardening; private escalation for vulnerabilities | Ready-for-review PR only for safe hardening; private escalation for vulnerabilities |

## What It Audits

Scope approved as written: all 12 nextgen repositories in the two app spaces (4 MetaBoost bots repos and 8 Podverse bots repos) and all four audit categories below. Analysis is passive and read-only; no active penetration testing, no exploit execution, and no repository mutation outside discarded scratch worktrees.

- **Auth, authz, and entitlement boundaries:** Missing auth middleware, broken ownership checks, IDOR risks, overly permissive CORS/cookie flags, JWT/session validation gaps, or entitlement bypasses.
- **Injection & input safety:** SQL/NoSQL injection, command injection, unsafe shell interpolation, SSRF, open redirects, path traversal, XSS/unsafe HTML rendering.
- **Secrets & privacy hygiene:** Accidental secret/token/PII logging, missing redaction in error handlers or telemetry, hardcoded credentials, overly broad `.env` exposure, or unredacted customer data in public outputs.
- **Supply-chain & CI/infra hardening:** Unpinned GitHub Actions (`uses:` not pinned to 40-char SHA), excessive `permissions:` blocks, `persist-credentials: false` omissions, untrusted PR code mixed with OIDC/secret jobs, insecure Dockerfile defaults, or unintended public network exposure.

## Disclosure & Routing Rules (Critical)

1. **Exploitable vulnerability or sensitive finding on a public repo → PRIVATE ESCALATION ONLY:**
   - **Never** open a public PR or public GitHub issue that reveals an exploitable flaw, secret, or attack path.
   - Write full details to `private-findings.md` on the runner machine and post a redacted high-priority alert to the **Security Scanner** room (and cross-notify the app's **General** room per `docs/notices.md` for security notices).
2. **Low-sensitivity defensive hardening → Ready-for-Review PR:**
   - Examples: pinning a GitHub Action to its commit SHA, adding `persist-credentials: false`, tightening a workflow `permissions:` block, adding a missing input length/type bound or `rel="noopener noreferrer"`.
   - Must pass all repo lint, type-check, and unit tests before opening the PR.
3. **Uncertain risk or architectural trade-off (non-sensitive) → GitHub Issue:**
   - When a pattern looks risky or inconsistent with org security guidance but the right fix requires operator product/architecture input, open a deduped GitHub Issue with proposed options and open questions.

### Fail-Closed Guardrails

- Classification is fail-closed: if a finding is classified `sensitive` or `exploitable`, has an unknown classification, or contains any secret/PII/exploit indicator, the disclosure gate blocks every public PR and public issue.
- Full details stay only in local `private-findings.md` on the runner machine (outside the repository); Element receives only a redacted high-priority alert.
- Only explicitly safe, low-sensitivity hardening patterns (for example SHA pinning, `persist-credentials: false`, workflow `permissions:` tightening, input bounds, or `rel="noopener noreferrer"`) may open a ready-for-review PR after all checks pass.
- A redaction scan runs on every public PR/issue body and every Element message.

## Approved Operator Decisions

- **Plan scope:** Approved full scope as written — all 12 nextgen repositories and all four audit categories, passive only. Safe hardening fixes may become ready-for-review PRs; uncertain non-sensitive risks become deduped issues; sensitive/exploitable findings use private escalation.
- **Private-escalation guardrails:** Fail-closed blocking as described above; full details only in local `private-findings.md`; redacted alert in the **Security Scanner** room plus a cross-notice to the app's **General** room per `docs/notices.md`; redaction scan on all public and Element output.
- **Element room/profile mapping:** Keep two profiles and two rooms — `podverse-security-scanner` → **Security Scanner** in **Podverse bots** space; `metaboost-security-scanner` → **Security Scanner** in **MetaBoost bots** space. Each profile has its own job directory, state, and publish credentials.

## Deliverables (Implementation Phase)

1. `docs/security-scanner.md` — audit checklist, strict public-vs-private disclosure matrix, and Element escalation rules.
2. `scripts/pr-bots/roles/security_scanner.py` — risk-weighted file selector (auth/API/workflows/Docker/K8s/redaction paths), prompt, and fail-closed disclosure gate (blocks public PR/issue if finding is classified `sensitive` or `exploitable`).
3. Unit tests verifying fail-closed private routing, SHA-pinning hardening checks, and redaction enforcement.
4. Dependencies: requires `pr-bot-harness` (`podverse/bots` PR #12) to land and `podverse/org-shared` PR #165 (merged).

## Handoff

- **Done:** Drafted and approved this plan; operator decisions recorded above.
- **Next agent work:** After `podverse/bots` PR #12 (`pr-bot-harness`) lands, implement the deliverables above and complete plan cleanup per `plan-completion` before marking any implementation PR ready.
- **Operator decisions:** None; all three resolved above.
- **Operator actions:** None yet.
- **Open questions and blockers:** `podverse/bots` PR #12 (`pr-bot-harness`) is still an open plan-only draft and must land before implementation can start.
