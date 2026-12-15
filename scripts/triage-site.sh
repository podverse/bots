#!/usr/bin/env bash
# Sourced by the publish scripts. Confirms the target is the operator's alpha site.
# TRIAGE_SITE is a JSON file outside this repository. It names issue_repo and env.
triage_site_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

triage_require_site() {
  local site root site_dir want_env
  want_env="${1:-}"
  site="${TRIAGE_SITE:-}"
  if [ -z "$site" ] || [ ! -f "$site" ]; then
    echo "REFUSED: set TRIAGE_SITE outside this repository" >&2
    exit 2
  fi
  root="$(cd "${triage_site_script_dir}/.." && pwd)"
  if [ -f "${root}/docs/triage.md" ]; then
    site_dir="$(cd "$(dirname "$site")" && pwd)"
    case "$site_dir" in
      "$root"|"$root"/*)
        echo "REFUSED: site file is inside the repository" >&2
        exit 2
        ;;
    esac
  fi
  if ! python3 - "$site" "$repo" "$want_env" <<'PY'
import json
import sys

path, repo, want = sys.argv[1:]
with open(path, encoding="utf-8") as handle:
    data = json.load(handle)
issue = data.get("issue_repo")
site_env = data.get("env")
if not isinstance(issue, str) or not isinstance(site_env, str):
    sys.exit(1)
if site_env != "alpha" or (want and want != "alpha"):
    sys.exit(1)
if issue != repo or "/" not in issue or "://" in issue or any(ch.isspace() for ch in issue):
    sys.exit(1)
PY
  then
    echo "REFUSED: public issues are alpha only" >&2
    exit 2
  fi
}
