#!/usr/bin/env bash
# Usage: comment-issue.sh <repo> <issue-number> <fingerprint> <reason> <body-file>
set -euo pipefail
repo="$1" issue="$2" fingerprint="$3" reason="$4" body_file="$5"
source "$(cd "$(dirname "$0")" && pwd)/triage-site.sh"
triage_require_site
state_file="${TRIAGE_STATE_FILE:-}"
if [ -z "$state_file" ]; then
  echo "REFUSED: set TRIAGE_STATE_FILE outside this repository" >&2
  exit 2
fi
repo_root="$(cd "$(dirname "$0")/.." && pwd)"
if [ -f "${repo_root}/docs/triage.md" ]; then
  state_dir="$(cd "$(dirname "$state_file")" && pwd)"
  case "$state_dir" in
    "$repo_root"|"$repo_root"/*)
      echo "REFUSED: state file is inside the repository" >&2
      exit 2
      ;;
  esac
fi

case "$reason" in
  changed|recovered|still-broken) ;;
  *) echo "REFUSED: reason" >&2; exit 2 ;;
esac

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
  if grep -Eiq -e "$p" "$body_file"; then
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

now="$(date +%s)"
last_epoch="$(jq -r --arg fp "$fingerprint" '(.comments // {})[$fp].last_comment_epoch // 0' "$state_file")"
last_reason="$(jq -r --arg fp "$fingerprint" '(.comments // {})[$fp].last_reason // ""' "$state_file")"
last_hash="$(jq -r --arg fp "$fingerprint" '(.comments // {})[$fp].body_sha256 // ""' "$state_file")"
if command -v sha256sum >/dev/null 2>&1; then
  body_hash="$(sha256sum "$body_file" | awk '{print $1}')"
else
  body_hash="$(shasum -a 256 "$body_file" | awk '{print $1}')"
fi

if [ "$reason" = "still-broken" ] && [ $((now - last_epoch)) -lt 86400 ]; then
  echo "SKIP: still-broken within 24h"
  exit 0
fi
if [ "$reason" = "recovered" ] && [ "$last_reason" = "recovered" ]; then
  echo "SKIP: already recovered"
  exit 0
fi
if [ "$reason" = "changed" ] && [ "$body_hash" = "$last_hash" ]; then
  echo "SKIP: unchanged body"
  exit 0
fi

labels="$(gh issue view "$issue" --repo "$repo" --json labels --jq '[.labels[].name] | join(",")')"
case ",$labels," in
  *,triage-bot,*) ;;
  *) echo "REFUSED: not a triage issue" >&2; exit 2 ;;
esac
case ",$labels," in
  *,env:alpha,*) ;;
  *) echo "REFUSED: public issues are alpha only" >&2; exit 2 ;;
esac

gh issue comment "$issue" --repo "$repo" --body-file "$body_file"

tmp="$(mktemp)"
jq --arg fp "$fingerprint" --arg reason "$reason" --arg hash "$body_hash" --argjson epoch "$now" \
  '.comments = (.comments // {}) | .comments[$fp] = {last_reason:$reason, last_comment_epoch:$epoch, body_sha256:$hash}' \
  "$state_file" >"$tmp"
mv "$tmp" "$state_file"
echo "COMMENTED: $issue"
