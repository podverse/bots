#!/usr/bin/env bash
# Docker isolation smoke test for the Plan 05 bot container topology.
# Requires Docker plus the org-shared Plan 01 base image and egress proxy image,
# and a built podverse-bots:local image. Uses a temporary prefix and cleans up.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/../.." && pwd)"
botctl="${repo_root}/containers/botctl.py"

if ! command -v docker >/dev/null 2>&1; then
  echo "REFUSED: docker CLI is not installed" >&2
  exit 2
fi
if ! docker image inspect podverse-bots:local >/dev/null 2>&1; then
  echo "REFUSED: podverse-bots:local is missing; run containers/image/build.sh first" >&2
  exit 2
fi
if ! docker image inspect org-sandbox-egress-proxy:local >/dev/null 2>&1; then
  echo "REFUSED: org-sandbox-egress-proxy:local is missing; build the org-shared proxy image first" >&2
  exit 2
fi

prefix="bots-smoke-$$"
state_dir="$(mktemp -d "${TMPDIR:-/tmp}/bots-smoke-state.XXXXXX")"
profile_a="podverse-general"
profile_b="metaboost-general"
container_a="${prefix}-${profile_a}"
container_b="${prefix}-${profile_b}"
proxy_a="${prefix}-egress-${profile_a}"

cleanup() {
  BOTS_STACK_PREFIX="${prefix}" python3 "${botctl}" down \
    --profile "${profile_a}" --profile "${profile_b}" \
    --state-dir "${state_dir}" >/dev/null 2>&1 || true
  docker rm -f "${container_a}" "${container_b}" "${proxy_a}" >/dev/null 2>&1 || true
  docker volume rm "${prefix}-data-${profile_a}" "${prefix}-data-${profile_b}" >/dev/null 2>&1 || true
  docker network rm "${prefix}_${profile_a}_internal" "${prefix}_${profile_b}_internal" "${prefix}_egress" >/dev/null 2>&1 || true
  rm -rf "${state_dir}"
}
trap cleanup EXIT

BOT_SMOKE_PREFIX="${prefix}" BOTS_STACK_PREFIX="${prefix}" python3 "${botctl}" up \
  --profile "${profile_a}" --profile "${profile_b}" \
  --command "sleep 600" \
  --state-dir "${state_dir}"

# 1. Hardening flags and resource limits.
readonly_root="$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "${container_a}")"
[[ "${readonly_root}" == "true" ]] || { echo "FAIL: rootfs is writable" >&2; exit 1; }
cap_drop="$(docker inspect -f '{{json .HostConfig.CapDrop}}' "${container_a}")"
[[ "${cap_drop}" == *'"ALL"'* ]] || { echo "FAIL: capabilities not dropped" >&2; exit 1; }
security_opt="$(docker inspect -f '{{json .HostConfig.SecurityOpt}}' "${container_a}")"
[[ "${security_opt}" == *"no-new-privileges:true"* ]] || { echo "FAIL: no-new-privileges missing" >&2; exit 1; }
binds="$(docker inspect -f '{{json .HostConfig.Binds}}' "${container_a}")"
[[ "${binds}" == "null" || "${binds}" == "[]" ]] || { echo "FAIL: unexpected host bind mount" >&2; exit 1; }
mounts="$(docker inspect -f '{{json .Mounts}}' "${container_a}")"
[[ "${mounts}" == *"/home/bot/.hermes"* ]] || { echo "FAIL: profile volume missing" >&2; exit 1; }
[[ "${mounts}" != *"/Users"* && "${mounts}" != *"docker.sock"* ]] || { echo "FAIL: host path mounted" >&2; exit 1; }
memory="$(docker inspect -f '{{.HostConfig.Memory}}' "${container_a}")"
[[ "${memory}" -gt 0 ]] || { echo "FAIL: memory limit missing" >&2; exit 1; }
cpus="$(docker inspect -f '{{.HostConfig.NanoCpus}}' "${container_a}")"
[[ "${cpus}" -gt 0 ]] || { echo "FAIL: cpu limit missing" >&2; exit 1; }
pids="$(docker inspect -f '{{.HostConfig.PidsLimit}}' "${container_a}")"
[[ "${pids}" -gt 0 ]] || { echo "FAIL: pids limit missing" >&2; exit 1; }

# 2. Internal network only for the bot; proxy dual-homed.
internal="$(docker network inspect -f '{{.Internal}}' "${prefix}_${profile_a}_internal")"
[[ "${internal}" == "true" ]] || { echo "FAIL: bot network is not internal" >&2; exit 1; }
bot_nets="$(docker inspect -f '{{json .NetworkSettings.Networks}}' "${container_a}")"
[[ "${bot_nets}" == *"${prefix}_${profile_a}_internal"* ]] || { echo "FAIL: internal network missing" >&2; exit 1; }
[[ "${bot_nets}" != *"${prefix}_egress"* ]] || { echo "FAIL: bot attached to egress bridge" >&2; exit 1; }
proxy_nets="$(docker inspect -f '{{json .NetworkSettings.Networks}}' "${proxy_a}")"
[[ "${proxy_nets}" == *"${prefix}_egress"* && "${proxy_nets}" == *"${prefix}_${profile_a}_internal"* ]] \
  || { echo "FAIL: proxy not dual-homed" >&2; exit 1; }
allowlist_file="${state_dir}/allowlists/${profile_a}.txt"
[[ -f "${allowlist_file}" ]] || { echo "FAIL: per-profile allowlist missing" >&2; exit 1; }
if grep -Eq '[*]' "${allowlist_file}"; then
  echo "FAIL: allowlist contains a wildcard" >&2
  exit 1
fi

# 3. Host filesystem isolation and no publisher credentials.
docker exec "${container_a}" sh -c '
  test ! -e /Users &&
  test ! -e /home/bot/.ssh &&
  test ! -e /var/run/docker.sock &&
  test ! -e /run/secrets
'
if docker exec "${container_a}" env | grep -Eq \
  '^(PR_BOT_|TEST_TRIAGE_|TRIAGE_APP_|BAO_TOKEN|VAULT_TOKEN|OPENBAO_TOKEN|GH_TOKEN|GITHUB_TOKEN|ALPHA_DEPLOY)'; then
  echo "FAIL: publisher credential variable visible in model container" >&2
  exit 1
fi
if docker exec "${container_a}" sh -c "find /home/bot/.hermes -type f \\( -name '*.pem' -o -name '*.p8' -o -name '*.key' \\) -print -quit" | grep -q .; then
  echo "FAIL: private-key file visible in model container" >&2
  exit 1
fi

# 4. Per-profile volume isolation.
docker exec "${container_a}" sh -c 'echo marker > /home/bot/.hermes/isolation-marker'
docker exec "${container_b}" sh -c 'test ! -e /home/bot/.hermes/isolation-marker'

# 5. Arbitrary outbound domain is blocked; direct egress is blocked too.
if docker exec "${container_a}" sh -c 'curl -sS --max-time 8 https://example.com >/dev/null 2>&1'; then
  echo "FAIL: blocked outbound domain succeeded" >&2
  exit 1
fi
if docker exec "${container_a}" sh -c 'curl -sS --max-time 8 --noproxy "*" https://example.com >/dev/null 2>&1'; then
  echo "FAIL: direct outbound connection succeeded" >&2
  exit 1
fi

echo "PASS: bot container isolation smoke"
