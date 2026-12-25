# Podverse

Podverse is one app. Its bots use the Podverse bots space in Element. The room
title is the job: General, Alpha - Triage, CI - Triage, Alpha - User testing, and
Support. Security notices and setup problems for this app go to General. An error
while Alpha - Triage is handling an alert stays in that room. [Notices](notices.md).

CI test triage follows [test-triage](test-triage.md). It is a separate profile,
room, and GitHub App from alert triage. Its own GitHub App reads Actions
artifacts and writes issues on `podverse/podverse` only, with no contents write.
The site file names the product repository, branch, and watched workflows; state,
private findings, handoffs, and decisions stay on the operator's computer. The
GitHub App key loads through OpenBao for completion, with a local mode-600 file
only during transition.

Triage for this app follows [triage](triage.md). The site file on the operator's
computer names the alpha origins, the namespace, and `podverse/podverse` as
`issue_repo`. Public issues are opened by the Podverse alpha triage GitHub
App. A personal GitHub account does not open them. This repository does not
list those hosts. They stay in `podverse/podverse`.

The read-only Role is `infra/k8s/alpha/examples/alert-triage-read/` in
`podverse/podverse`. Podverse rooms can read and search the public
`podverse/podverse` repository through their read-only checkout, and can look up
a public `podverse/podverse` issue by number through the read-only issue
lookup. Triage can also request an on-demand redacted `podverse-alpha` cluster
summary through the same read-only flow; no raw logs are returned.

Deploy waits for this app are in
`docs/operations/observability/AGENT-ALERT-TRIAGE.md` in `podverse/podverse`.
Migration init containers while older pods stay Ready, and a single web or
management-web restart for the runtime-config sidecar, are not faults. Do not
propose automatic migrations. Do not propose silencing `ArgoAppDegraded`. Open
an issue when a migrate Job failed, or when the app is degraded for a different
reason.

[User testing](user-testing.md) is this app. It is not a MetaBoost job.

The word help on its own is a script in each room. [Room help](room-help.md).
