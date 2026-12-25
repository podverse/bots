# Room help

The word `help` on its own is a script in that room. The model does not write
the reply.

The reply says what the room does, which commands that room honors, and the
name of every credential that room can use. Each credential is `set`, `missing`,
or `empty`. The reply never includes a value.

A room is not routed until that list exists for it. Alpha and beta are different
rooms. They do not share a topic URL, a token, or a tag. A credential added to
a room is added to that room's list in the same change.

Alpha - Triage in the Podverse bots space may hold the Podverse alpha alert
topic, the Podverse alpha triage Tailscale auth key, and the Podverse alpha
triage GitHub App key. It does not hold a MetaBoost topic, a beta topic, or
the MetaBoost GitHub App. Alpha - Triage in the MetaBoost bots space may hold
the MetaBoost alpha alert topic, the MetaBoost alpha triage Tailscale auth
key, and the MetaBoost alpha triage GitHub App key. It does not hold a
Podverse topic or the Podverse GitHub App.
CI - Triage in the Podverse bots space may hold the CI test-triage GitHub App
key and its site/state path configuration. It does not hold the alert topic,
a Tailscale auth key, a MetaBoost credential, or a personal GitHub token.
Alpha - User testing may hold the model provider key, the alpha sim password,
and the alpha sim refresh tokens. It does not hold an alert topic or a GitHub
App. A personal GitHub account is not a credential for these rooms.

The machine copy of the list stays on the operator's computer. This file is the
contract. It does not name a host.
