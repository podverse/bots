#!/usr/bin/env bash
# Fail closed if the model/agent container environment or profile volume holds
# publisher credentials or private-key material.
set -euo pipefail

hermes_home="${HERMES_HOME:-/home/bot/.hermes}"
private_marker="BEGIN PRIVATE"" KEY"

while IFS='=' read -r name value; do
  case "${name}" in
    PR_BOT_APP_PRIVATE_KEY|PODVERSE_PR_BOT_APP_PRIVATE_KEY|METABOOST_PR_BOT_APP_PRIVATE_KEY|\
    TEST_TRIAGE_APP_PRIVATE_KEY|GITHUB_APP_PRIVATE_KEY|*_GITHUB_APP_PEM|\
    BAO_TOKEN|VAULT_TOKEN|OPENBAO_TOKEN|GH_TOKEN|GITHUB_TOKEN|*ALPHA_DEPLOY*)
      echo "REFUSED: model container holds forbidden environment variable ${name}" >&2
      exit 2
      ;;
  esac
  case "${value}" in
    *"${private_marker}"*)
      echo "REFUSED: model container holds private-key material in ${name}" >&2
      exit 2
      ;;
    ghs_*|github_*|"ts""key-"*|hvs.*)
      echo "REFUSED: model container holds publisher token material in ${name}" >&2
      exit 2
      ;;
  esac
done < <(env)

if [[ -d "${hermes_home}" ]]; then
  if find "${hermes_home}" -type f \
      \( -name '*.pem' -o -name '*.p8' -o -name '*.key' -o -name 'github-app*' -o -name '*private*key*' \) \
      -print -quit 2>/dev/null | grep -q .; then
    echo "REFUSED: model container home contains a private-key file" >&2
    exit 2
  fi
  while IFS= read -r env_file; do
    [[ -n "${env_file}" ]] || continue
    if grep -Eiq \
      '^[[:space:]]*(export[[:space:]]+)?(PR_BOT_|TEST_TRIAGE_|TRIAGE_.*(APP_PRIVATE_KEY|APP_KEY_FILE|APP_PEM)|BAO_TOKEN|VAULT_TOKEN|OPENBAO_TOKEN|GH_TOKEN|GITHUB_TOKEN|.*ALPHA_DEPLOY)' \
      "${env_file}"; then
      echo "REFUSED: model container profile env holds publisher credential names" >&2
      exit 2
    fi
    if grep -Fq "${private_marker}" "${env_file}"; then
      echo "REFUSED: model container profile env holds private-key material" >&2
      exit 2
    fi
  done < <(find "${hermes_home}" -type f \( -name '.env' -o -name '*.env' \) -print 2>/dev/null)
fi
