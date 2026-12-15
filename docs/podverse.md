# Podverse

Podverse is one app. Its bots use the Podverse bots space in Element. The room
title is the job: General, Triage, User testing, and Support. Security notices and setup problems for this app go to General. An error while Triage is handling an alert stays in Triage. [Notices](notices.md).

Triage for this app follows [triage](triage.md). The site file on the operator's
computer names the alpha origins, the namespace, and `podverse/podverse` as
`issue_repo`. This repository does not list those hosts. They stay in
`podverse/podverse`.

The read-only Role is `infra/k8s/alpha/examples/alert-triage-read/` in
`podverse/podverse`.

Deploy waits for this app are in
`docs/operations/observability/AGENT-ALERT-TRIAGE.md` in `podverse/podverse`.
Migration init containers while older pods stay Ready, and a single web or
management-web restart for the runtime-config sidecar, are not faults. Do not
propose automatic migrations. Do not propose silencing `ArgoAppDegraded`. Open
an issue when a migrate Job failed, or when the app is degraded for a different
reason.

[User testing](user-testing.md) is this app. It is not a MetaBoost job.
