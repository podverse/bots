#!/usr/bin/env bash
# Install or remove the macOS LaunchAgent that reconciles bot containers.
# This writes only paths and a launchd plist; it never handles credentials.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/../.." && pwd)"
label="com.podverse.bots.containers"
target="${HOME}/Library/LaunchAgents/${label}.plist"
domain="gui/$(id -u)"

usage() {
  cat <<'EOF'
Usage: install-launchd.sh [install|uninstall]

  install    Render and load ~/Library/LaunchAgents/com.podverse.bots.containers.plist
  uninstall  Unload and remove that LaunchAgent plist (containers are left untouched)
EOF
}

action="${1:-install}"
case "${action}" in
  uninstall)
    if [[ -f "${target}" ]]; then
      launchctl bootout "${domain}" "${target}" >/dev/null 2>&1 || true
      rm -f "${target}"
      echo "removed ${target}"
    else
      echo "no LaunchAgent installed"
    fi
    exit 0
    ;;
  install) ;;
  -h|--help)
    usage
    exit 0
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac

command -v docker >/dev/null 2>&1 || {
  echo "REFUSED: docker CLI is not installed" >&2
  exit 2
}
python_bin="${PYTHON_BIN:-$(command -v python3 || true)}"
[[ -n "${python_bin}" ]] || {
  echo "REFUSED: python3 is not installed" >&2
  exit 2
}
botctl_path="${repo_root}/containers/botctl.py"
[[ -f "${botctl_path}" ]] || {
  echo "REFUSED: botctl.py is missing" >&2
  exit 2
}
log_dir="${HOME}/Library/Logs/podverse-bots"
state_dir="${BOTS_STATE_DIR:-${HOME}/.local/state/podverse-bots}"
mkdir -p "${HOME}/Library/LaunchAgents" "${log_dir}"

python3 - "${script_dir}/${label}.plist.template" "${target}" \
  "${python_bin}" "${botctl_path}" "${repo_root}" "${log_dir}" \
  "${state_dir}" "${PATH}" <<'PY'
import sys
from pathlib import Path
from xml.sax.saxutils import escape

template_path, target_path = sys.argv[1], sys.argv[2]
values = sys.argv[3:]
keys = (
    "__PYTHON__",
    "__BOTCTL__",
    "__REPO__",
    "__LOG_DIR__",
    "__STATE_DIR__",
    "__PATH__",
)
text = Path(template_path).read_text(encoding="utf-8")
for key, value in zip(keys, values):
    text = text.replace(key, escape(value))
Path(target_path).write_text(text, encoding="utf-8")
PY
chmod 0644 "${target}"
launchctl bootout "${domain}" "${target}" >/dev/null 2>&1 || true
launchctl bootstrap "${domain}" "${target}"
launchctl kickstart -k "${domain}/${label}" >/dev/null 2>&1 || true
echo "installed ${target}"
