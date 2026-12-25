#!/usr/bin/env bash
# Refuse state files and secret-shaped text in a public checkout.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

fail=0
while IFS= read -r path; do
  base="$(basename "$path")"
  case "$base" in
    state.json|site.json|decision.json|decisions.json|test-triage-site.json|test-triage-decision.json|test-triage-decisions.json|private-findings.md|handoffs.md|*.env|*.pem|*.p8|*.key)
      echo "refused state or secret file: $path" >&2
      fail=1
      ;;
  esac
done < <(git ls-files)

# Detection strings are split so this file does not contain them whole.
needles=(
  "BEGIN $(printf '%s' 'PRIVATE KEY')"
  "ts""key-"
  "github_""pat_"
  "ntfy"".""sh/"
  ".ts"".net"
)
while IFS= read -r path; do
  case "$path" in
    scripts/*|.github/*) continue ;;
  esac
  for needle in "${needles[@]}"; do
    if grep -F -q -e "$needle" "$path"; then
      echo "refused secret-shaped text in $path" >&2
      fail=1
    fi
  done
done < <(git ls-files)

exit "$fail"
