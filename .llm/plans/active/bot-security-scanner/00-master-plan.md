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

## Deliverables (Implementation Phase)

1. `docs/security-scanner.md` — audit checklist, strict public-vs-private disclosure matrix, and Element escalation rules.
2. `scripts/pr-bots/roles/security_scanner.py` — risk-weighted file selector (auth/API/workflows/Docker/K8s/redaction paths), prompt, and fail-closed disclosure gate (blocks public PR/issue if finding is classified `sensitive` or `exploitable`).
3. Unit tests verifying fail-closed private routing, SHA-pinning hardening checks, and redaction enforcement.
4. Dependencies: requires `pr-bot-harness` and `podverse/org-shared` PR #165.
