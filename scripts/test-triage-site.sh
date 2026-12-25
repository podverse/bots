#!/usr/bin/env bash
# Sourced by the test triage publish/comment scripts.
# Confirms the site, state, and decision paths are outside the public repository.
test_triage_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
test_triage_root="$(cd "${test_triage_script_dir}/.." && pwd)"

test_triage_outside_repo() {
  local path="$1" label="$2" parent real_root real_parent
  if [ ! -f "${test_triage_root}/docs/test-triage.md" ]; then
    return 0
  fi
  parent="$(dirname "$path")"
  if [ ! -d "$parent" ]; then
    parent="$(dirname "$parent")"
  fi
  real_root="$(cd "$test_triage_root" && pwd -P)"
  real_parent="$(cd "$parent" 2>/dev/null && pwd -P)" || real_parent=""
  if [ -z "$real_parent" ]; then
    echo "REFUSED: ${label} path cannot be resolved" >&2
    exit 2
  fi
  case "${real_parent}/" in
    "${real_root}/"*)
      echo "REFUSED: ${label} is inside this repository" >&2
      exit 2
      ;;
  esac
}

test_triage_require_site() {
  local site="${TEST_TRIAGE_SITE:-}"
  if [ -z "$site" ] || [ ! -f "$site" ]; then
    echo "REFUSED: set TEST_TRIAGE_SITE outside this repository" >&2
    exit 2
  fi
  test_triage_outside_repo "$site" "site file"
}

test_triage_require_state() {
  local state="${TEST_TRIAGE_STATE_FILE:-${HOME}/.hermes/jobs/podverse-ci-triage/state.json}"
  if [ ! -f "$state" ]; then
    echo "REFUSED: state file does not exist; run the digest first" >&2
    exit 2
  fi
  test_triage_outside_repo "$state" "state file"
}

test_triage_require_decision() {
  local decision="${1:-}"
  if [ -z "$decision" ] || [ ! -f "$decision" ]; then
    echo "REFUSED: decision file not found" >&2
    exit 2
  fi
  test_triage_outside_repo "$decision" "decision file"
}
