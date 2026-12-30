# Podverse bots

How the organization's bots behave. This repository holds prompts, personalities,
and the scripts that publish or refuse a result. Podverse and MetaBoost are
separate apps. Each app has its own Element space, its own agents, and its own
site file.

It does not hold runtime state. Alert cursors, issue fingerprints, private findings,
handoffs, listener sessions, tokens, and logs stay on the computer that runs the bot.
Do not push them here.

Every repository checkout on a computer that runs a bot is read-only for agents.
Change prompts, scripts, or docs only on the operator's working computer in a sibling
worktree and PR. Never edit or leave any bot-running checkout dirty; stop and report
a dirty checkout instead. A Hermes or Matrix chat bot asked for a change replies with
a ready-to-paste prompt for the operator's coding-agent session; it does not edit
files, run git, sync, or publish. Passive PR-authoring maintenance bots are a separate
class: they use isolated scratch clones outside every checkout and publish only through
the deterministic scripts documented in [docs/pr-bot-harness.md](docs/pr-bot-harness.md).

Product facts stay in the product repository:
[podverse/podverse](https://github.com/podverse/podverse) or
[podverse/metaboost](https://github.com/podverse/metaboost). This repository says
what the bot may do with those facts. It does not list a deployment's hosts. The
operator's site file does. [docs/site.example.json](docs/site.example.json) is the
shape, with placeholder origins.

## Model policy

Every passive bot, triage, and CI-triage model call uses a pinned standard
OpenCode Go chat model and explicit reasoning level through the fail-closed guard
in [docs/model-policy.md](docs/model-policy.md). The guard checks the profile,
live Go catalog, reasoning support, and Go usage before any provider request.

```bash
python3 scripts/model-policy/model_policy.py \
  --profile podverse-code-cleaner --role code-cleaner
python3 scripts/model-policy/test_model_policy.py
```

## Stack

The operator brings the computer. These choices are fixed:

- [Hermes](https://hermesagent.com) runs the jobs.
- Matrix is the chat, and Element is the client. A fresh chat is `!new` on its own
  line. Do not tell a person to type a command that starts with `/`. The matrix.org
  access token lasts about four hours. The computer that runs the bot refreshes it.
  A token copied from Element does not last. The login includes a Matrix device.
  Without that device, the homeserver accepts the connection and rejects every send.
- Room replies are text. The bot does not send voice messages.
- One Matrix login may serve several rooms. Each room is its own agent, with its own
  memory and its own tools. A route on that login picks the agent. The room title is
  the job. An environment job puts the environment first, as in Alpha - Triage
  and Alpha - User testing. The space names the app: Podverse bots
  or MetaBoost bots.
- GitHub holds public issues. Each app's issues are opened by that app's GitHub
  App, not by a personal account. The model never holds the key. A script in this
  repository publishes, and it refuses bodies that look like secrets or personal data.

## Podverse

| Job | What it does |
| --- | --- |
| [Triage](docs/triage.md) | Reads the Podverse alert topic, checks that namespace read-only, and opens a GitHub issue or keeps the finding private. [App notes](docs/podverse.md). |
| [CI test triage](docs/test-triage.md) | Sweeps failed nightly and smoke runs, classifies failures, and opens or updates deduped issues with proposed fixes. |
| [User testing](docs/user-testing.md) | Runs the alpha listener script once a day and posts a short summary. The script decides every request. |

## MetaBoost

| Job | What it does |
| --- | --- |
| [Triage](docs/triage.md) | Reads the MetaBoost alert topic, checks that namespace read-only, and opens a GitHub issue as the MetaBoost alpha triage GitHub App. The issue says the cluster was not read only when that check does not succeed. [App notes](docs/metaboost.md). |

## Passive PR bots

The shared harness in [docs/pr-bot-harness.md](docs/pr-bot-harness.md) runs
passive PR-authoring maintenance bots for both apps. Each role gets its own
profile and Element room in each space: `Code Cleaner`, `Security Scanner`,
`Guidance Auditor`, `Docs Sync`, `CI Optimizer`, `Dep Hygiene`, `Test Gaps`, and
`Architecture Drift`.
MetaBoost repositories route to the **MetaBoost bots** space; Podverse and all
other org-wide repositories route to the **Podverse bots** space.

[Architecture Drift](docs/architecture-drift.md) validates the LikeC4 models
weekly and proposes focused `bot/docs/...` diagram PRs in the owning repository
(`org-shared` for public/dev diagrams, `k.podcastdj.com` for private infra).

These bots open ready-for-review PRs only when the deterministic verification gate
passes, open deduped issues when an operator decision is unclear, and keep
sensitive security findings private in `private-findings.md`. They label every bot
PR with `pr-bot` and `pr-bot:<role>` (Architecture Drift uses `pr-bot:docs` on
`bot/docs/<slug>`), cap at three open bot PRs per repository
across all roles and three per role (site-configurable), skip quietly before
cloning or calling the model at either cap, use one private Podverse organization
GitHub App shared by both Element spaces with short-lived installation tokens, and
never merge.

Each app space has a General room, created with the space. Security notices for that app, and setup problems broader than one job, go there. An error while a job is doing that job stays in that job's room. [Notices](docs/notices.md).

One job per agent. A Podverse agent does not handle MetaBoost, and a MetaBoost agent does not handle Podverse. Triage does not run user testing.

All scheduled passive model-calling jobs share one single-flight queue with bounded wait,
bounded pending depth, deterministic pre-model candidate filters, smaller context caps,
batched triage priority calls, local model-call budgets, and OpenCode Go usage ceilings.
The design, operator installation, and quiet-skip behavior are in
[docs/passive-queue.md](docs/passive-queue.md). Queue state and budgets stay on the
operator's computer, never in this repository or a profile checkout.

The hardened per-profile bot container topology, egress allowlist proxy,
model-vs-publisher credential separation, lifecycle wrapper, and migration
checklist are in [docs/bot-containers.md](docs/bot-containers.md).

## License

[GNU AGPL-3.0](LICENSE), the same license as Podverse.
