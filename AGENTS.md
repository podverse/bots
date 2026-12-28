# AGENTS.md

This repository is public. It holds how the organization's bots behave: prompts,
personalities, and publish scripts. Podverse and MetaBoost are distinct apps.
Keep each app's notes in its own doc: [docs/podverse.md](docs/podverse.md) and
[docs/metaboost.md](docs/metaboost.md). Shared job steps stay in the job doc.

Do not commit runtime state or anything learned from a run. That includes alert
cursors, fingerprints, private findings, handoffs, session files, tokens, keys,
passwords, logs, customer text, and a person's email, name, or account id. Those
files stay on the operator's computer.

Do not name an operator's machines, home network, or chat room ids. The operator
brings the computer. Hermes, Matrix, Element, and GitHub are the stack. A
matrix.org access token lasts about four hours. The computer that runs the bot
refreshes it. A token copied from Element does not last. The login includes a
Matrix device. Without that device, the homeserver accepts the connection and
rejects every send. Do not put a token in this repository.

Room replies are text. The bot does not send voice messages.

The Element room title is the job: General, Triage, User testing. Every app
space has a General room, created with the space. Podverse bots and MetaBoost
bots are separate spaces. A Hermes profile name may include the app, because
that name is not the room title.

Security notices for an app, and setup problems broader than one job, go to
that app's General room. An error while a job is doing that job stays in that
job's room. The apps do not share these notices. [docs/notices.md](docs/notices.md).

Deployment hosts stay out of this repository. The operator's site file names the
alpha origins, the namespace, the issue repository, and the Role path. A clone
uses its own file. [docs/site.example.json](docs/site.example.json) is the shape.
The alert topic URL stays in the agent's environment.

Product facts stay in the product repository: `podverse/podverse` or
`podverse/metaboost`. A change to what a bot may do is a change in this
repository. `scripts/check-public.sh` refuses state files and secret-shaped text
before a push is trusted. The GitHub Action runs that check.

Passive model calls follow [docs/model-policy.md](docs/model-policy.md): each
role pins its standard OpenCode Go model and reasoning, and the shared guard
fails closed before any provider request. Operator-only profile normalization
and changing the role model map require operator action or approval.

## Bot classes and checkout isolation

Triage and observer bots read alerts, logs, and repositories on the computer that
runs them. Their checkouts are read-only for agents, and they never edit files, run
git writes, push branches, or open pull requests.

Passive PR-authoring maintenance bots are a separate class. They run only through
the deterministic harness in [docs/pr-bot-harness.md](docs/pr-bot-harness.md):
each run clones an isolated scratch clone under the profile's job directory outside
every checkout, applies a validated patch, runs the configured verification gate,
and discards the scratch clone. They publish only through the scripts in
`scripts/pr-bots/`, with short-lived GitHub App installation tokens, push only
`bot/<role>/<slug>` branches, label every bot PR with `pr-bot` and
`pr-bot:<role>`, open ready-for-review PRs (never drafts), respect the repo-wide
cap of three open bot PRs per repository and the per-role cap of three, skip
quietly before cloning or calling the model at either cap, and never merge.
Sensitive findings
stay in local `private-findings.md` and are never public.

Every repository checkout on a computer that runs bots is read-only for agents.
Make changes only on the operator's working computer in a sibling worktree and PR;
never edit or leave dirty any repository checkout on a machine that runs bots. If one is dirty, stop and
report it. A Hermes or Matrix chat bot asked for a change does not edit files, run git,
sync, or publish. It returns a short ready-to-paste prompt for the operator's
coding-agent session, naming the repo and behavior to change, with no secrets.

Commits must keep the operator's configured Git identity. Never override it (`-c user.name`/
`user.email`, `--author`, `GIT_AUTHOR_*`, `GIT_COMMITTER_*`) or use an agent/tool name or
placeholder email. Stop if identity is missing.
