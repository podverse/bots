#!/usr/bin/env bash
# Usage: publish-issue.sh <repo> <env> <title> <body-file> <fingerprint>
set -euo pipefail
repo="$1" env="$2" title="$3" body_file="$4" fingerprint="$5"
source "$(cd "$(dirname "$0")" && pwd)/triage-site.sh"
triage_require_site "$env"

patterns=(
  'tskey-[A-Za-z0-9-]+'
  'gh[pousr]_[A-Za-z0-9]{20,}'
  'github_pat_[A-Za-z0-9_]{20,}'
  'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.'
  'BEGIN [A-Z ]*PRIVATE KEY'
  '[a-z]+://[^ /:@]+:[^ /@]+@'
  '(password|passwd|secret|token|api[_-]?key|authorization)[^[:alnum:]]{0,3}[:=]'
  'ntfy\.sh/'
  '\.ts\.net'
  '100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+'
  '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
)
for p in "${patterns[@]}"; do
  if grep -Eiq -e "$p" "$body_file" || printf '%s' "$title" | grep -Eiq -e "$p"; then
    echo "REFUSED: matches pattern: $p" >&2
    exit 2
  fi
done

if command -v gitleaks >/dev/null 2>&1; then
  gitleaks detect --no-git --source "$body_file" --no-banner --redact >/dev/null || {
    echo "REFUSED: gitleaks finding" >&2
    exit 2
  }
fi

marker="Triage fingerprint: $fingerprint"
existing="$(gh issue list --repo "$repo" --state open --label triage-bot \
  --search "\"$marker\" in:body" --json number --jq '.[0].number // empty')"

if [ -n "$existing" ]; then
  echo "ALREADY_OPEN: $existing"
  exit 0
fi

printf '\n\n---\n%s\n' "$marker" >>"$body_file"
gh issue create --repo "$repo" --title "$title" --body-file "$body_file" \
  --label triage-bot --label "env:$env"
