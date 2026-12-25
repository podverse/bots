#!/usr/bin/env bash
# Usage: comment-test-issue.sh <decision-file>
# Applies comment decisions to open ci-test-bot issues.
set -euo pipefail
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/test-triage-site.sh
source "${script_dir}/test-triage-site.sh"
if [ "$#" -ne 1 ]; then
  echo "Usage: comment-test-issue.sh <decision-file>" >&2
  exit 2
fi
test_triage_require_site
test_triage_require_state
test_triage_require_decision "$1"
exec python3 "${script_dir}/test-triage-digest.py" --comment "$1"
