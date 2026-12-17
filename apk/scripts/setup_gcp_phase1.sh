#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${GCP_PROJECT_ID:-}"
if [[ -z "${PROJECT_ID}" ]]; then
  echo "[x] Set GCP_PROJECT_ID first. Example:"
  echo "    export GCP_PROJECT_ID=my-agent-valley-proj"
  exit 1
fi

command -v gcloud >/dev/null 2>&1 || {
  echo "[x] gcloud CLI not found. Run this inside Google Cloud Shell."
  exit 1
}

echo "[1/3] Setting active project: ${PROJECT_ID}"
gcloud config set project "${PROJECT_ID}"

echo "[2/3] Enabling Google Colab API & Google Drive API..."
gcloud services enable   colaboratory.googleapis.com   drive.googleapis.com

echo "[3/3] Verifying enabled APIs..."
gcloud services list --enabled   --filter="config.name:(colaboratory.googleapis.com OR drive.googleapis.com)"   --format="table(config.name,state)"

echo ""
echo "Next: open docs/OAUTH_CHECKLIST.md to create OAuth 2.0 Android + Web clients."
echo "Remember: send header  x-goog-user-project: ${PROJECT_ID}  on every Colab API call."
