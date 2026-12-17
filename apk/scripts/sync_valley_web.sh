#!/usr/bin/env bash
set -euo pipefail

SRC_HTML="${1:-../../valley_v16.html}"
WEB_DIR="./www"

if [[ ! -f "${SRC_HTML}" ]]; then
  echo "[x] valley_v16.html not found at: ${SRC_HTML}"
  echo "    Usage: ./scripts/sync_valley_web.sh /path/to/valley_v16.html"
  exit 1
fi

mkdir -p "${WEB_DIR}"
cp "${SRC_HTML}" "${WEB_DIR}/valley_v16.html"
echo "[OK] Synced ${SRC_HTML} -> ${WEB_DIR}/valley_v16.html"
