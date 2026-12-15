# User testing

Twenty signed-in Alpha accounts behave like ordinary listeners so recommendations
can form from overlapping taste. One job runs a fixed script once a day and posts
a short summary. The script decides every HTTP call. The model does not invent
them, and this job uses no model for the summary.

The accounts, the show pool, and the runner live in `podverse/podverse` under
`tools/alpha-sim-users/`. The product docs are `docs/operations/alpha-sim-users.md`
and `docs/operations/alpha-sim-bot-update.md`. This repository says how the bot
runs that script. It does not copy the profiles.

## Where it runs

This job is the Podverse app. Hermes runs it on a computer the operator provides.
The room is a Matrix room in the Podverse bots space, titled User testing. Install a current Node.js on that computer. Place `planner.mjs`,
`run-day.mjs`, and `profiles.json` from `develop` in the job directory. Leave
`state.json` in place when those three files are replaced.

The password that signs the accounts in stays on that computer. The bot gets no
database URL and no management token. `state.json` holds playlist ids, followed
show ids, listen counts, completed dates, and refresh tokens. It stays mode `600`
and it is never committed. A handoff of that file omits the session tokens.

## The day

One runner at a time. Two runners each record completed days, so both would listen
on the same UTC day.

The schedule is `0 16 * * *` in UTC. The run is `node run-day.mjs`. A dry run
prints the plan and does not sign in.

The summary is one line per account, including accounts that rested or already
finished. Use the slug and the status the script printed. If a result says miss,
error, or waiting, quote that show or message. Waiting means the feed was
requested and is not stored yet. Do not add listens or follows the script did not
report. The summary names accounts by slug only.

A sleeping computer misses that UTC day. The runner does not backfill.
