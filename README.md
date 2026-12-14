# Podverse bots

How a Podverse bot behaves. This repository holds prompts, personalities, and the
scripts that publish or refuse a result.

It does not hold runtime state. Alert cursors, issue fingerprints, private findings,
handoffs, listener sessions, tokens, and logs stay on the computer that runs the bot.
Do not push them here.

The product facts stay in [podverse/podverse](https://github.com/podverse/podverse).
This repository says what the bot may do with those facts.

## Stack

The operator brings the computer. These choices are fixed:

- [Hermes](https://hermesagent.com) runs the jobs.
- Matrix is the chat, and Element is the client. A fresh chat is `!new` on its own
  line. Do not tell a person to type a command that starts with `/`.
- One Matrix login may serve several rooms. Each room is its own agent, with its own
  memory and its own tools. A route on that login picks the agent.
- GitHub holds public issues. The model never holds the token. A script in this
  repository publishes, and it refuses bodies that look like secrets or personal data.

## Jobs

| Job | What it does |
| --- | --- |
| [Triage](docs/triage.md) | Reads alert notifications, checks one namespace read-only, and opens a GitHub issue or keeps the finding private. |
| [User testing](docs/user-testing.md) | Runs the alpha listener script once a day and posts a short summary. The script decides every request. |

One job per agent. Triage does not run user testing.

## License

[GNU AGPL-3.0](LICENSE), the same license as Podverse.
