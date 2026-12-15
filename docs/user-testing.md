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
The room is a Matrix room in the Podverse bots space, titled Alpha - User testing. The word help on its own lists this room's commands and credential names, never a value. [Room help](room-help.md). Install a current Node.js on that computer. Place `planner.mjs`,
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

The room message is a short count: how many completed, how many did not, and
how many rested. The full day is a markdown file kept in storage. Someone in
the room can ask for a date, and the bot sends the file stored for that date.
If the date is unclear, or more than one file could match, the bot asks which
date. Accounts that did not finish come first. Completed and rested accounts follow.
If a result says miss, error, or waiting, quote that show or message. Waiting
means the feed was requested and is not stored yet. Do not add listens or
follows the script did not report. The summary names accounts by slug only.

A sleeping computer misses that UTC day. The runner does not backfill.
