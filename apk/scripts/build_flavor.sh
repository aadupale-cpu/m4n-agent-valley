#!/usr/bin/env bash
set -euo pipefail

FLAVOR="${1:-public}"
if [[ "${FLAVOR}" != "personal" && "${FLAVOR}" != "public" ]]; then
  echo "[x] Flavor must be 'personal' or 'public'."
  exit 1
fi

if [[ "${FLAVOR}" == "public" ]]; then
  cp ./www/public_onboarding.html ./www/index.html
  echo "[OK] Active entry: Zero-Touch Public Onboarding (Cells 1-6 automated)."
else
  if [[ -f ./www/personal_launcher.html ]]; then
    cp ./www/personal_launcher.html ./www/index.html
  fi
  echo "[OK] Active entry: Personal 1-Tap Launcher (bound to COLD Drive)."
fi

node ./scripts/bundle_bridge.mjs "${FLAVOR}"

export VALLEY_FLAVOR="${FLAVOR}"
echo "[OK] Ready for: npx cap sync android"
