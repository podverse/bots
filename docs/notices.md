# Notices

Each app has a General room in its own Element space. The apps do not share
notices. A Podverse notice is not posted in the MetaBoost space, and a
MetaBoost notice is not posted in the Podverse space.

| What happened | Where it is posted |
| --- | --- |
| A security notice for that app | That app's General room |
| Setup is wrong for that app, and the problem is broader than one job | That app's General room |
| A job fails while doing that job | That job's room |
| An app credential is due within 7 days, or its due date has passed | That app's General room |
| A credential that is not tied to one app is due within 7 days, or its due date has passed | The operator's own General room |

An Alpha - Triage alert line stays in that room. An error while that job is
handling an alert stays there too. A topic that is not saved, a site file that
is present but wrong, or a digest that is not scheduled is setup, so it goes to
that app's General room. A missing site file stays quiet until issue filing starts.
The text names the problem. It does not include a topic URL, a token, or a
room id.

Each long-lived credential or token has a due date. The 90-day credentials
rotate on one shared date, together; another item may use its own due date. A
reminder is daily, starting 7 days before its due date, and continues each day
after the date until the date moves or the item is removed. The reminder names
the credential and does not include its value. An app's reminder stays in that
app's General room. A credential that is not tied to one app is reminded in the
operator's own General room.

The operator's own machine notices are not this repository. They go to the
operator's own General room, not into an app room and not into a job room.
That includes the gateway coming online and the gateway restarting. An app
room does not get a copy.

The rooms share one matrix.org login. An access token from that homeserver
lasts about four hours, and the old token is revoked when that time ends.
Copying the token out of Element does not last. The computer that runs the
bot trades a refresh token for a new access token before the four hours are
up. That login includes a Matrix device. Without the device, the homeserver
accepts the connection and rejects every send. A failed refresh is a machine notice. It goes to the operator's own
General room, not into an app room.
