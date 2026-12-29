# Architecture Drift

`architecture-drift` is a weekly passive PR-authoring maintenance bot. It
validates the LikeC4 architecture models, compares recent merged changes across
the next-gen repositories against those models, and proposes small,
ready-for-review diagram PRs when real architecture drift is found.

## Identity and routing

| Field | Value |
| --- | --- |
| Hermes profile | `podverse-architecture-drift` (and `metaboost-architecture-drift` for the MetaBoost bots space) |
| Element room | **Architecture Drift** in **Podverse bots** (and in **MetaBoost bots**) |
| Model | DeepSeek V4.1 Flash 1214 (`opencode-go/deepseek-v4.1-flash`), reasoning `high`; [model policy](model-policy.md) |
| Branch / labels | `bot/docs/<slug>` with `pr-bot` and `pr-bot:docs` |
| PR posture | Ready-for-review PR only; never draft; never auto-merge |
| Cap | Max 3 open bot PRs per repo across roles; max 3 per role (site-configurable); `bot/docs/*` and `pr-bot:docs` count toward the architecture-drift role |
| Schedule | Weekly, after the shared queue and profile setup are verified |

Diagram ownership:

- **`podverse/org-shared`** owns public/dev diagrams in
  `docs/architecture`.
- **`podverse/k.podcastdj.com`** owns private infrastructure diagrams in
  `docs/architecture`.
- Private infrastructure details are never copied into `podverse/org-shared`.
- The bot edits only `.c4`/`.likec4` model files (and LikeC4 config when
  required) under `docs/architecture/`; runtime source, manifests, migrations,
  secrets, and other roles' files are refused.

## What it checks

- Runs `likec4 validate` against
  `podverse/org-shared/docs/architecture` and
  `podverse/k.podcastdj.com/docs/architecture`.
- Compares recent merged PRs across `org-shared`, `k.podcastdj.com`,
  `pv-nixos-flake`, `podverse`, `metaboost`, and `bots` against the Level 1-2
  and selective Level 3 `.c4` models.
- Flags real drift: new or removed services, changed authentication or
  authorization boundaries, new domains or environments, and changed
  sandbox/broker flows.
- Ignores legacy v4 repositories and minor code changes. Deterministic
  prefilter and `collect_evidence` hooks bound context; clean non-diagram
  repositories skip before any model call.

## PR vs issue routing

- **Ready-for-review PR:** focused, unambiguous diagram correction in the owning
  diagram repository with all configured checks passing.
- **GitHub issue:** ambiguous architecture intent or a change requiring operator
  design input, using a deduped issue with options.
- **Private:** sensitive findings stay in local `private-findings.md` and never
  appear in public PR or issue text.

## Operator rollout

Run these steps on the bot host after the updated `podverse/bots` scripts are
installed. Keep site files, state, and findings outside every repository
checkout.

1. **Install and verify the LikeC4 CLI.** Install `likec4` on the bot host with
   the operator's normal package tooling and confirm it runs offline. The
   deployable site file must include `cd docs/architecture && likec4 validate`
   in the check list for both `podverse/org-shared` and
   `podverse/k.podcastdj.com`; the deterministic verification gate then fails
   closed if the CLI is missing or a model is invalid.

2. **Add the owning repositories to the site file.** In the operator's site file
   outside the repository (for example `~/.hermes/pr-bot-site.json`), keep the
   existing `podverse/org-shared` and `podverse/k.podcastdj.com` entries routed
   to the `podverse` space, and prepend `cd docs/architecture && likec4 validate`
   to each entry's `checks` list. The recent-PR comparison reads only merged PR
   metadata from the six next-gen repositories, so the shared Podverse PR-bot
   App must be installed on them with Pull requests read access (already in the
   standard App permissions).

3. **Install the updated bot scripts.** Update the installed `pr_bot_run.py`,
   `pr_bot_common.py`, `publish_pr.py`, `roles/architecture_drift.py`, and
   `model_policy.py` beside the existing bot job scripts. Keep `model_policy.py`
   discoverable beside the runner or point `MODEL_POLICY_SCRIPT` at its
   installed path. Do not copy repository checkouts into a profile.

4. **Create and normalize the profile.** Create the
   `podverse-architecture-drift` Hermes profile and room route, then apply the
   standard PR-bot profile settings: provider `opencode-go`, model
   `deepseek-v4.1-flash`, base URL
   `https://opencode.ai/inference/go/v1`, reasoning `low` in the profile
   (scheduled runs override to the policy role reasoning `high`), empty provider
   fallbacks, and disabled CLI toolsets:

   ```bash
   hermes -p podverse-architecture-drift config set platform_toolsets.cli '[]'
   hermes -p podverse-architecture-drift tools list
   ```

   Add only the path pointer `PASSIVE_QUEUE_SCRIPT` to the profile `.env`
   (for example `~/.hermes/passive-queue/queue.py`) and ensure
   `OPENCODE_GO_API_KEY` and the shared PR-bot App credentials load without
   printing values. Run the model guard for the new role:

   ```bash
   python3 scripts/model-policy/model_policy.py \
     --profile podverse-architecture-drift --role architecture-drift
   ```

   A safe refusal exits `2`; fix the profile or credential setup before
   continuing.

5. **Reconcile the room.** Update the Podverse bots room manifest with the
   **Architecture Drift** room and route, then reconcile only the new room:

   ```bash
   python3 scripts/sync-podverse-rooms.py --room podverse-architecture-drift
   ```

   The publish layer creates the `pr-bot` and `pr-bot:docs` labels on first use
   if they do not already exist on the owning repository.

6. **Choose state outside the repository.** Use a state file under the profile
   job directory, for example
   `~/.hermes/jobs/podverse-architecture-drift/state.json`, so checkouts stay
   clean and read-only.

7. **Dry-run both owning repositories.** Dry-run validates routing and the site
   file without queue state, network calls, or model requests:

   ```bash
   python3 scripts/pr-bots/pr_bot_run.py \
     --site ~/.hermes/pr-bot-site.json \
     --state ~/.hermes/jobs/podverse-architecture-drift/state.json \
     --role architecture-drift --repo podverse/org-shared --dry-run

   python3 scripts/pr-bots/pr_bot_run.py \
     --site ~/.hermes/pr-bot-site.json \
     --state ~/.hermes/jobs/podverse-architecture-drift/state.json \
     --role architecture-drift --repo podverse/k.podcastdj.com --dry-run
   ```

8. **Run one live pass per repository.** Trigger the job once manually through
   the shared queue and confirm the result is `SKIP`, `SKIP_NO_CANDIDATES`, or a
   focused PR/issue; verify branch names use `bot/docs/...`, labels are
   `pr-bot` and `pr-bot:docs`, verification checks include `likec4 validate`,
   and scratch cleanup is clean.

9. **Enable the weekly schedule.** On the bot host, add two weekly Hermes cron
   entries for the `podverse-architecture-drift` profile using the same runner
   arguments shown in step 7 without `--dry-run`: one for `podverse/org-shared`
   at `0 6 * * 1` UTC and one for `podverse/k.podcastdj.com` at `5 6 * * 1`
   UTC, or an equivalent staggered weekly time. Both invocations go through the
   shared passive queue under the same profile key; keep the five-minute
   stagger to avoid queue contention. The queue and budgets stay on the bot
   host, never in this repository. Leave MetaBoost schedules disabled unless a
   MetaBoost repository later owns architecture diagrams.

10. **Observe and pause if needed.** Watch the first weekly runs for
    `SKIP_MODEL`, `usage-*`, `budget-*`, and queue skip reasons. Pause or remove
    the two cron entries immediately if waits exceed 300 seconds, the queue
    fills, or usage ceilings trigger repeatedly. Disabling the schedule is
    reversible and requires no repository change.

Never paste tokens, private infrastructure details, or room credentials into
issues, PRs, docs, or shell history. The bot never merges a PR.
