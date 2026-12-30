#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/../.." && pwd)"
base_image="${BOT_BASE_IMAGE:-ghcr.io/podverse/org-sandbox:latest}"
local_tag="${BOT_IMAGE_TAG:-podverse-bots:local}"
hermes_version="${HERMES_AGENT_VERSION:-0.19.0}"

if ! command -v docker >/dev/null 2>&1; then
  echo "REFUSED: docker CLI is not installed" >&2
  exit 2
fi
if ! docker image inspect "${base_image}" >/dev/null 2>&1; then
  echo "REFUSED: base image ${base_image} is missing; build podverse/org-shared sandbox/image first" >&2
  exit 2
fi

docker build \
  -f "${script_dir}/Dockerfile" \
  --build-arg "BOT_BASE_IMAGE=${base_image}" \
  --build-arg "HERMES_AGENT_VERSION=${hermes_version}" \
  -t "${local_tag}" \
  "${repo_root}"
echo "built ${local_tag} from ${base_image}"
