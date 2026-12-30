# Hardened bot containers

This is the Plan 05 implementation slice for moving the always-on Podverse and
MetaBoost bots on the bot host off unconstrained login processes and onto the
Plan 01 hardened OCI base image. The repository holds the thin bots image,
per-profile container topology, per-profile egress allowlist proxy, strict
model-vs-publisher credential boundary, lifecycle wrapper, tests, and the
migration checklist below.

The existing host scripts and host profile workflow continue to work. Container
mode is opt-in until the operator completes the migration and live verification
on the bot host.

## Prerequisites and start gate

Before starting container mode, confirm:

1. `podverse/org-shared` Plan 01 is merged on `main`: `sandbox/image/` and
   `sandbox/egress-proxy/` exist and the local images are built on the bot host.
2. Plan 02 is merged on `main`: the hardened launcher and the
   `dev-sandbox`/`podverse-agent-<handle>` patterns are present.
3. Docker Desktop is installed and running on the bot host. The wrapper never
   mounts the Docker socket into a bot container.
4. The operator can apply per-profile OpenBao policies and store each profile's
   publisher credentials under `secret/bots/<profile>/runner` as described in
   [Per-profile OpenBao and publisher credentials](#per-profile-openbao-and-publisher-credentials).
5. The bot host has enough RAM for the per-profile limits in
   `containers/manifest.json`. The manifest caps each container and the proxy;
   adjust limits there only after reviewing total concurrent memory.

Plan 05 live verification is a stop point on the bot host: the coding
environment can build and test the startable slice, but the operator owns the
MacBook Air isolation, egress-block, and dry-run checks below.

## Layout

| Path | Purpose |
| --- | --- |
| `containers/manifest.json` | Profile inventory, egress groups, resource limits |
| `containers/botctl.py` | Validate/render/build/up/down/status lifecycle wrapper |
| `containers/image/Dockerfile` | Thin `podverse-bots` layer over the Plan 01 base image |
| `containers/image/entrypoint.sh` | Fail-closed model-container entrypoint |
| `containers/image/guard-model-home.sh` | Refuses publisher credentials/private keys in the model container |
| `containers/image/model-exec.py` | Runs a prompt from stdin in the container's Hermes runtime |
| `containers/bin/model-hermes` | Host `HERMES_BIN` bridge into the profile container |
| `containers/bin/publisher-run` | Host deterministic publisher wrapper with per-profile OpenBao credentials |
| `containers/openbao/bot-profile-policy.hcl.template` | One-profile OpenBao read policy template |
| `containers/launchd/` | LaunchAgent template and installer for reboot reconciliation |
| `containers/tests/` | Unit tests and Docker isolation smoke test |

## Thin bots image

Build the Plan 01 image and proxy first, then the bots layer:

```bash
./sandbox/image/build.sh
./sandbox/egress-proxy/egress-proxy.sh build
python3 containers/botctl.py build
```

`containers/image/Dockerfile` starts from the `org-shared` hardened base image,
installs the pinned Hermes Agent runtime in `/opt/hermes`, renames the non-root
account to `bot`, copies the bot scripts read-only into `/opt/podverse-bots`,
and adds the model-home guard. Containers run as `bot` with:

- `--read-only` root filesystem and `tmpfs` scratch for `/tmp`, `/run`, and
  user cache/config/data directories;
- `--cap-drop=ALL` and `--security-opt=no-new-privileges:true`;
- exactly one per-profile named volume at `/home/bot/.hermes`, and no host home,
  `~/.ssh`, `~/.config/*`, Keychain, or Docker socket mount;
- one per-profile `--internal` Docker network plus its own egress proxy.

## Per-profile egress proxy

Each profile gets a dedicated proxy container, named
`bots-egress-<profile>`, attached to the shared outbound bridge network and the
profile's own internal network. The bot container attaches only to its internal
network and reaches the internet only through `HTTP_PROXY`/`HTTPS_PROXY` pointing
at its proxy.

Allowlists are rendered from `containers/manifest.json` outside the repository:
exact FQDNs only, no wildcards, IP addresses, localhost, schemes, or paths. The
approved groups are:

- `matrix`: the Matrix homeserver (default `matrix.org`; override one exact
  homeserver with `BOT_MATRIX_HOMESERVER` or `--matrix-homeserver`);
- `llm`: the configured `opencode-go` provider endpoints and model catalog;
- `github`: read-only API/clone endpoints for triage and passive roles;
- `registry`: package registries needed for lint/unit-test checks.

Profiles are assigned only the groups they need. `podverse-user-testing` gets
only Matrix by default; add exact product hosts through an operator-reviewed
extra file at `$BOTS_STATE_DIR/extra-allowlist/<profile>.txt` (one hostname per
line, same validation). Arbitrary outbound domains are denied by the Plan 01
Squid configuration.

## Strict model-vs-publisher credential separation

The container topology keeps two boundaries:

1. **Model/agent container** (`bots-<profile>`): runs Hermes, the Matrix
   gateway, and model calls. It never receives GitHub App private keys, OpenBao
   tokens, or `gh`/git push write credentials. Its profile `.env` may hold only
   model/Matrix configuration. `guard-model-home.sh` refuses startup if the
   container environment or profile volume contains publisher credential names,
   private-key files, or private-key material.
2. **Deterministic publisher** (`containers/bin/publisher-run`): runs on the
   host scheduler with the bot's existing scripts, validates diffs, runs
   redaction and verification checks, mints 1-hour `ghs_` installation tokens
   from the App key, and pushes only `bot/<role>/<slug>` branches. It reads only
   that profile's OpenBao path and points `HERMES_BIN` at
   `containers/bin/model-hermes`, which sends the model prompt over stdin into
   the profile's container and forwards no host credentials or secrets.

### Per-profile OpenBao and publisher credentials

OpenBao administration and policy changes are operator/admin actions. Apply one
policy per profile from `containers/openbao/bot-profile-policy.hcl.template`,
replacing `PROFILE` with the exact profile name. Grant only read on that
profile's path; never wildcard profiles, never grant `alpha-deploy`, and do not
let one bot read another bot's path.

Store each profile's publisher material at `secret/bots/<profile>/runner` with:

- `env`: profile configuration and credential names/values for that profile
  (for example App id/installation id and model/profile settings);
- `github_app_pem`: that profile's GitHub App private key.

The publisher wrapper loads the path with `bao kv get -format=json`, strips
host personal/administrative credential variables from the child environment,
rejects forbidden key names (OpenBao tokens, `alpha-deploy`, App key file
entries, and personal `GH_TOKEN`/`GITHUB_TOKEN` values), validates any `GH_TOKEN`
is a short-lived `ghs_` installation token, injects the App key only into the
host publisher process, and never prints values. The model container is reached
through `docker exec` without forwarding the publisher environment.

Do not keep App private-key files in a profile volume copied into the model
container. Rotate any key that was copied there, store it in OpenBao, and remove
the model-container copy before starting container mode.

## Lifecycle and resource management

`containers/manifest.json` sets per-profile memory, CPU, and PID limits and
per-proxy limits so concurrent bot profiles cannot exhaust the bot host.
`botctl.py up` starts the dedicated proxy before the profile container, sets
`--restart unless-stopped`, and refuses to attach to an existing internal
network that is not actually internal.

On macOS, install the LaunchAgent so the containers come back after login/reboot
without an unconstrained login process:

```bash
bash containers/launchd/install-launchd.sh install
```

It runs `botctl.py up --all` at load and every 300 seconds to reconcile Docker
Desktop or missing containers. Remove it with:

```bash
bash containers/launchd/install-launchd.sh uninstall
```

A generated Compose file is also available for operators who prefer Compose:

```bash
python3 containers/botctl.py render --format compose --out "$HOME/.local/state/podverse-bots/compose.yaml"
docker compose -f "$HOME/.local/state/podverse-bots/compose.yaml" up -d
```

The render command also writes the generated per-profile allowlists beside the
Compose file, mode `600`. Runtime state and generated files stay outside the
repository.

## Migration checklist

Run these steps on the bot host after the start gate passes. Use one concrete
profile at a time; replace `podverse-code-cleaner` with the profile being moved.

1. **Pause existing host scheduling** for that profile (Hermes cron/gateway and
   any launchd job that starts it). Do not run the host gateway and container
   gateway for the same profile at the same time.
2. **Back up host state** with mode `700` copies of
   `~/.hermes/profiles/podverse-code-cleaner` and
   `~/.hermes/jobs/podverse-code-cleaner`.
3. **Preserve findings and host publisher state**: keep
   `private-findings.md`, `handoffs.md`, `state.json`, `site.json`, decisions,
   and scratch directories on the host publisher side with mode `600`. Do not
   copy `private-findings.md` or other bots' files into the model container
   volume.
4. **Sanitize the profile for the model container**: remove GitHub App private
   key files/references, OpenBao token variables, `gh`/git push credentials, and
   publisher-only `state.json`/`site.json` entries from the profile `.env` and
   profile directory. Keep only Matrix/Element session state, profile config,
   memory, and model provider settings. If a private key was present, rotate it
   and store the new key at the profile's OpenBao path.
5. **Store publisher credentials in OpenBao** at
   `secret/bots/podverse-code-cleaner/runner` and apply the single-profile
   policy. Verify access with the per-profile policy only; confirm it cannot
   read another profile or `secret/data/.../alpha-deploy`.
6. **Create the profile volume and import sanitized state** after
   `botctl.py up --profile podverse-code-cleaner` has created the volume. Stop
   the container, stream only the sanitized profile directory into the volume,
   fix ownership to `bot`, and start it again. Verify the Matrix device/session
   is the existing one and the room sends/receives a short text message.
7. **Wrap deterministic schedules** with the host publisher, for example:

   ```bash
   python3 containers/bin/publisher-run --profile podverse-code-cleaner -- \
     python3 scripts/pr-bots/pr_bot_run.py --site /path/to/site.json \
     --state /path/to/state.json --role code-cleaner --dry-run
   ```

   The production schedule drops `--dry-run` only after the dry-run and one
   live pass are verified. Keep the existing schedule offsets and passive queue.
8. **Verify isolation and egress on the bot host** (operator stop point):
   - Confirm `docker inspect` shows read-only rootfs, dropped capabilities,
     no-new-privileges, one profile volume, no host home/config/Docker socket
     bind, and memory/CPU/PID limits.
   - Confirm a container cannot read host home files and cannot see another
     profile's marker file in its volume.
   - Confirm a blocked outbound domain fails through the proxy while the
     profile's Matrix/LLM endpoints work.
   - Confirm no publisher credential names or private-key files appear in the
     model container (`env`, `/home/bot/.hermes`, `/run/secrets`).
   - Run a dry-run triage pass and a passive PR-bot dry-run inside the
     containerized path end to end.
9. **Enable the LaunchAgent** and observe one reboot/login reconciliation cycle.
10. **Rollback**: stop the container/profile proxy, restore the backup host
    profile/job directories, remove the sanitized container volume only after
    confirming host state and findings are intact, and re-enable the previous
    host schedule.

## Automated checks

Run the repository checks and container unit tests:

```bash
bash scripts/check-public.sh
git diff --check
python3 containers/tests/test_botctl.py
python3 scripts/model-policy/test_model_policy.py
python3 scripts/passive-queue/test_queue.py
python3 scripts/pr-bots/test_pr_bot_common.py
python3 scripts/pr-bots/test_pr_bot_run.py
python3 scripts/pr-bots/test_publish_pr.py
python3 scripts/pr-bots/test_publish_issue.py
python3 scripts/test_triage_digest.py
python3 scripts/test_test_triage_sweep.py
```

When Docker and the Plan 01 images are available, run the isolation smoke test:

```bash
bash containers/tests/isolation-smoke.sh
```

The smoke test uses a temporary container/network/volume prefix, checks
hardening flags, host and cross-profile volume isolation, blocked egress,
credential separation, and cleans up its temporary containers and volumes.
