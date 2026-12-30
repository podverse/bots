#!/usr/bin/env bash
set -euo pipefail

umask 077

if [[ -z "${BOT_PROFILE:-}" ]]; then
  echo "REFUSED: BOT_PROFILE is required" >&2
  exit 2
fi
if [[ ! "${BOT_PROFILE}" =~ ^[a-z0-9][a-z0-9-]{0,63}$ ]]; then
  echo "REFUSED: invalid BOT_PROFILE" >&2
  exit 2
fi

export HERMES_HOME="${HERMES_HOME:-/home/bot/.hermes}"
/usr/local/bin/guard-model-home.sh

mkdir -p "${HERMES_HOME}/jobs/${BOT_PROFILE}"
chmod 0700 "${HERMES_HOME}" "${HERMES_HOME}/jobs/${BOT_PROFILE}" 2>/dev/null || true

exec "$@"
