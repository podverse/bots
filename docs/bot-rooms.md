# Bot room setup

The source of truth is split by Element space:

- **Podverse bots:** [docs/bot-rooms/podverse.json](bot-rooms/podverse.json)
  and [scripts/sync-podverse-rooms.py](../scripts/sync-podverse-rooms.py)
- **MetaBoost bots:** [docs/bot-rooms/metaboost.json](bot-rooms/metaboost.json)
  and [scripts/sync-metaboost-rooms.py](../scripts/sync-metaboost-rooms.py)

Each manifest lists the space's title, avatar, and route room, plus each room's
profile/route, title, description (room topic), and avatar filename.

Run one space reconciler on the operator's computer:

```bash
python3 scripts/sync-podverse-rooms.py
python3 scripts/sync-metaboost-rooms.py
```

Useful options:

- `--dry-run` reports planned changes without changing Element or config.
- `--room PROFILE_OR_TITLE` limits the run to one or more rooms. Repeat the flag
  or pass comma-separated values, for example `--room metaboost-docs-sync` or
  `--room "Docs Sync"`. With no `--room`, the whole space manifest is processed.
  A targeted run skips reconciling the space itself and checks only the selected
  rooms.
- `--assets-dir` defaults to [docs/room-avatars](room-avatars/).
- `--hermes-home` defaults to `~/.hermes` and supplies the local Hermes Matrix
  login and `profile_routes`.

The script prompts hidden for the operator's personal Matrix access token; never
pass a token on the command line or write it to a file.

Behavior:

- Missing rooms are created in the matching space, invited to the Hermes bot,
  joined to the space, given their avatar, and added to `profile_routes`.
- Existing spaces and rooms are matched by profile route or title. Only fields
  that differ from the manifest are updated: space/room title, topic/description,
  avatar, space membership, Hermes membership, or the profile route.
- Matching spaces and rooms with matching fields are left untouched, including
  their avatar. Unchanged rooms only perform read requests (state and avatar
  comparison); no room creation or state writes occur for them.
- Rooms are never deleted. The script does not call any Matrix delete or leave
  endpoint.
- On a Matrix `429` rate limit, the script reports the server's `Retry-After`
  wait (seconds, falling back to `retry_after_ms`) and stops without automatic
  retries. Wait for that time and rerun, or use `--room` to process one room at a
  time.
- Personal-bot rooms are outside this repository and have a separate setup.

Avatar files use the room's space ground color and one gold line icon per job.
Podverse rooms use a deep indigo ground; MetaBoost rooms use gray. The space
pictures `podverse-bots.jpg` and `metaboost-bots.jpg` use the same grounds. The
script compares avatar bytes with the current room picture before uploading,
so reruns do not change a matching picture. The operator's personal Matrix access
token is used only in memory for room administration; the bot login from Hermes
joins the new rooms. Personal-room pictures are maintained with the separate
personal setup and are not stored here.
