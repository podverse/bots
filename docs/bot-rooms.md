# Bot room setup

[docs/bot-rooms.json](bot-rooms.json) is the source of truth for the Element
spaces and rooms in the Podverse and MetaBoost bot spaces. It lists each space's
title, avatar, and route room, and each room's space, profile/route, title,
description (room topic), and avatar filename.

Run the reconciler on the operator's computer:

```bash
python3 scripts/sync-bot-rooms.py --assets-dir /path/to/room-assets
```

Avatar files live in [docs/room-avatars](room-avatars/); `--assets-dir` defaults
there and can be overridden with a run-time path. `--hermes-home` defaults to
`~/.hermes` and reads the local Hermes Matrix login and `profile_routes` from
there. The script prompts hidden for the operator's personal Matrix access token;
never pass a token on the command line or write it to a file. Use `--dry-run` to
report planned changes without changing Element or config.

Behavior:

- Missing rooms are created in the matching space, invited to the Hermes bot,
  joined to the space, given their avatar, and added to `profile_routes`.
- Existing spaces and rooms are matched by profile route or title. Only fields
  that differ from the manifest are updated: space/room title, topic/description,
  avatar, space membership, Hermes membership, or the profile route.
- Matching spaces and rooms with matching fields are left untouched, including
  their avatar.
- Rooms are never deleted. The script does not call any Matrix delete or leave
  endpoint.
- Personal-bot rooms are outside this repository and have a separate setup.

Avatar files use the room's space ground color and one gold line icon per job.
Podverse rooms use a deep indigo ground; MetaBoost rooms use gray. The space
pictures `podverse-bots.jpg` and `metaboost-bots.jpg` use the same grounds. The
script compares avatar bytes with the current room picture before uploading,
so reruns do not change a matching picture. The operator's personal Matrix access
token is used only in memory for room administration; the bot login from Hermes
joins the new rooms. Personal-room pictures are maintained with the separate
personal setup and are not stored here.
