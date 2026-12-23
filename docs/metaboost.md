# MetaBoost

MetaBoost is a separate app in the same organization. Its bots use the MetaBoost
bots space in Element. The room title is the job. The space is created with a
General room. Security notices and setup problems for this app go there. An error while Alpha - Triage is handling an alert stays in that room. [Notices](notices.md). Alpha - Triage is the other room. A later User testing or Support room
for this app is created in this space, and the title stays the job. The word help on its own is a script in each room. [Room help](room-help.md).

Triage for this app follows [triage](triage.md). It is its own agent, its own
topic, and its own site file. The site file names the alpha origins, the
namespace, and `podverse/metaboost` as `issue_repo`. This repository does not
list those hosts. They stay in `podverse/metaboost`, in
`docs/operations/observability/AGENT-ALERT-TRIAGE.md`.

Public issues are alpha only, in `podverse/metaboost`. They are opened by the
MetaBoost alpha triage GitHub App, installed on that repository only, with
issues read and write. A personal GitHub account does not open them. The
labels `triage-bot` and `env:alpha` are on that repository.

The read-only Role example is `infra/k8s/alpha/examples/alert-triage-read/` in
`podverse/metaboost`, for namespace `metaboost-alpha` and group
`metaboost-alpha-triage`. That folder is not applied from the repository.
A public issue says the cluster was not read only when the namespace check
does not succeed. This agent does not read logs. MetaBoost rooms can read and
search the public `podverse/metaboost` repository through their read-only
checkout, and can look up a public `podverse/metaboost` issue by number through
the read-only issue lookup. Triage can also request an on-demand redacted
`metaboost-alpha` cluster summary through the same read-only flow; no raw logs
are returned.

Deploy waits for this app live in that same MetaBoost alert-triage doc.
