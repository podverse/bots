# Security Scanner

`security-scanner` is a passive PR-authoring maintenance bot. It scans the 9
Podverse organization nextgen repositories for significant security
vulnerabilities, privacy regressions, and high-risk operational bugs. Analysis
is read-only and passive: no active penetration testing, no exploit execution,
and no repository mutation outside discarded scratch worktrees.

## Identity and routing

| Field | Podverse & org-wide | MetaBoost |
| --- | --- | --- |
| Hermes profile | `podverse-security-scanner` | `metaboost-security-scanner` |
| Element room | **Security Scanner** in **Podverse bots** | **Security Scanner** in **MetaBoost bots** |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`), reasoning `high`; [model policy](model-policy.md) | Same |
| PR cap | Max 3 open bot PRs per repo across roles; max 3 per role (site-configurable) | Same |
| PR posture | Ready-for-review PR only for safe hardening; private escalation for vulnerabilities | Same |

MetaBoost repositories (`podverse/metaboost`,
`podverse/metaboost-registry`) route to the MetaBoost bots space. Podverse
repositories route to the Podverse bots space. Each profile has its own job
directory and state, and both spaces share the single Podverse PR-bot App
credentials.

## Audit checklist

All four categories are in scope across the 9 nextgen repositories:

- **Auth, authz, and entitlement boundaries:** missing auth middleware, broken
  ownership checks, IDOR risks, overly permissive CORS or cookie flags,
  JWT/session validation gaps, and entitlement bypasses.
- **Injection and input safety:** SQL/NoSQL injection, command injection, unsafe
  shell interpolation, SSRF, open redirects, path traversal, XSS, and unsafe HTML
  rendering.
- **Secrets and privacy hygiene:** accidental secret/token/PII logging, missing
  redaction in error handlers or telemetry, hardcoded credentials, overly broad
  `.env` exposure, and unredacted customer data in public outputs.
- **Supply-chain and CI/infra hardening:** unpinned GitHub Actions (`uses:` not
  pinned to a 40-character commit SHA), excessive workflow `permissions:`
  blocks, missing `persist-credentials: false`, untrusted PR code mixed with
  OIDC/secret jobs, insecure Dockerfile defaults, and unintended public network
  exposure.

## Disclosure matrix

| Finding class | Examples | Routing | Details location | Public output |
| --- | --- | --- | --- | --- |
| Exploitable vulnerability or sensitive finding | Auth bypass, missing ownership check, secret exposure, attack path, customer PII | **Private escalation only** | Local `private-findings.md` on the runner, mode 600 outside the repo | **Never** open a public PR or issue. Only a redacted high-priority alert in **Security Scanner** plus a cross-notice in the app's **General** room. |
| Unknown classification or any secret/PII/exploit indicator | Missing classification, unrecognized label, token-shaped text, exploit steps | **Fail closed to private escalation** | Same as above | Blocked from every public PR and public issue; redacted Element notice only. |
| Low-sensitivity defensive hardening | Pin a GitHub Action to a commit SHA, add `persist-credentials: false`, tighten workflow `permissions:`, add an input bound, add `rel="noopener noreferrer"` | Ready-for-review PR only after all configured checks pass | Diff and PR body contain only the hardening rationale | Allowed only with a low-sensitivity classification and a clean redaction scan. |
| Uncertain non-sensitive risk or architecture trade-off | Inconsistent security pattern whose intended fix needs operator input | Deduped GitHub issue with options and open questions | Issue body without sensitive details | Allowed only when no sensitive/exploitable/secret/PII indicator is present. |

## Fail-closed guardrails

- **Classification is fail-closed.** A finding classified `sensitive` or
  `exploitable`, an unknown or missing classification, or any secret/PII/exploit
  indicator is routed to `private` and blocks every public PR and public issue.
- **Full details stay local.** `private-findings.md` stays in the profile's job
  directory outside the repository. The model never includes it in public title,
  body, patch, or chat text.
- **Only explicitly safe hardening may open a PR.** The deterministic
  validator refuses patches outside the safe hardening surfaces unless they carry
  an unambiguous hardening marker, refuses more than 8 changed files, and rejects
  guardrail paths (`.env*`, secrets, keys, migrations, lockfiles, runtime state,
  `.llm`, `.git`, generated output).
- **Redaction runs on every public and Element output.** PR titles/bodies, issue
  titles/bodies, and Element messages must pass the shared redaction scanner
  before anything is posted. A match fails closed and reports only the pattern
  name, never the matched value.
- **No credentials or direct publishing.** The model never receives GitHub App
  keys, never pushes branches, never opens PRs or issues directly, and never
  merges. Publishing goes through the shared harness with short-lived
  installation tokens and the repo-wide and per-role 3-open-bot-PR caps
  (label-or-branch counted, with `pr-bot` and `pr-bot:security-scanner`
  labels).

## Element escalation rules

1. Sensitive/exploitable findings post a **redacted high-priority alert** to the
   **Security Scanner** room for that app's space. The alert contains only the
   repository, fingerprint, classification, finding count, and a note that
   details remain local; it never contains the finding text, attack path,
   secret, PII, log dump, room id, or token.
2. Per [notices.md](notices.md), a security notice for an app is cross-notified
   to that app's **General** room as a short redacted notice. Podverse notices
   stay in the Podverse space and MetaBoost notices stay in the MetaBoost space;
   the apps do not share notices.
3. A job error while doing its own work stays in that job's **Security Scanner**
   room. Setup problems broader than one job or cross-app notices follow
   `docs/notices.md`.
4. Every Element message passes the same redaction scan as public GitHub text.
   The bot sends text only and never voice messages.

## Candidate selection and deterministic checks

- **Risk-weighted file selector:** `select_candidates` prioritizes auth/API,
  workflows, Docker, K8s, and redaction paths over generic files while respecting
  shared path guardrails and optional external risk scores.
- **SHA-pinning checks:** `find_unpinned_actions` and
  `check_workflow_hardening` detect remote `uses:` references not pinned to a
  40-character commit SHA, omitted `persist-credentials: false`, and
  `permissions: write-all`.
- **Disclosure gate:** `disclosure_gate` and `route_action` implement the
  fail-closed public/private routing above; `validate_patch` invokes the gate on
  every PR decision.
- **Redaction helpers:** `assert_element_message`, `format_private_alert`, and
  `format_general_notice` scan Element output and never include finding details.
- **Verification gate:** every configured repository lint, type-check, and unit
  test command must pass in the scratch clone before a PR opens.

## Implementation and checks

- Role module: `scripts/pr-bots/roles/security_scanner.py`.
- Documentation: `docs/security-scanner.md`.
- Unit tests: `scripts/pr-bots/test_security_scanner.py` cover fail-closed
  private routing, SHA-pinning hardening checks, redaction enforcement, risk
  selection, and patch guardrails.
- Pre-model gate: `prefilter` returns flagged workflow-hardening files plus at
  most 8 risk-weighted candidates from `select_candidates`; clean slices skip
  without a model call. Context caps are 8,000 bytes per file and 32,000 bytes
  total; queue, usage, and budget controls are in
  [passive-queue.md](passive-queue.md).
- Requires the shared harness in `scripts/pr-bots/`, org-wide PR-bot governance,
  and the operator's site/state/credential provisioning described in
  [pr-bot-harness.md](pr-bot-harness.md).
