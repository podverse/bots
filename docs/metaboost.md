# MetaBoost

MetaBoost is a separate app in the same organization. Its bots use the MetaBoost
bots space in Element. The room title is the job. The space is created with a
General room. Security notices and setup problems for this app go there. An error while Triage is handling an alert stays in Triage. [Notices](notices.md). Triage is the other room. A later User testing or Support room
for this app is created in this space, and the title stays the job.

Triage for this app follows [triage](triage.md). It is its own agent, its own
topic, and its own site file. The site file names the alpha origins, the
namespace, and `podverse/metaboost` as `issue_repo`. This repository does not
list those hosts. They stay in `podverse/metaboost`, in
`docs/operations/observability/AGENT-ALERT-TRIAGE.md`.

Public issues are alpha only, in `podverse/metaboost`. The token is issues read
and write on that repository. The labels `triage-bot` and `env:alpha` are on
that repository.

The read-only Role example is `infra/k8s/alpha/examples/alert-triage-read/` in
`podverse/metaboost`, for namespace `metaboost-alpha` and group
`metaboost-alpha-triage`. That folder is not applied from the repository.
Until the GitOps copy is in the cluster, this agent posts alert titles. It
does not read logs.

Deploy waits for this app live in that same MetaBoost alert-triage doc.
