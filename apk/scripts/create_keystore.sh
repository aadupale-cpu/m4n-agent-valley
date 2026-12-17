#!/usr/bin/env bash
set -euo pipefail

KEYSTORE_PATH="${1:-./m4n-valley.jks}"
KEY_ALIAS="${ANDROID_KEY_ALIAS:-m4n-valley}"

if [[ -f "${KEYSTORE_PATH}" ]]; then
  echo "[!] Keystore already exists at ${KEYSTORE_PATH}. Refusing to overwrite."
  exit 1
fi

command -v keytool >/dev/null 2>&1 || {
  echo "[x] keytool not found. Install OpenJDK 17 first."
  exit 1
}

read -r -s -p "Enter keystore password (min 8 chars): " STORE_PASS
echo
read -r -s -p "Enter key password (press Enter to match keystore password): " KEY_PASS
echo
KEY_PASS="${KEY_PASS:-$STORE_PASS}"

if [[ ${#STORE_PASS} -lt 8 ]]; then
  echo "[x] Password must be at least 8 characters."
  exit 1
fi

keytool -genkeypair -v   -keystore "${KEYSTORE_PATH}"   -alias "${KEY_ALIAS}"   -keyalg RSA   -keysize 2048   -validity 10000   -storepass "${STORE_PASS}"   -keypass "${KEY_PASS}"   -dname "CN=m4n Agent Valley, OU=Engineering, O=m4n, L=Ho Chi Minh City, S=HCMC, C=VN"

echo ""
echo "=== OAuth Fingerprints (paste SHA-1 into Google Cloud Console) ==="
keytool -list -v -keystore "${KEYSTORE_PATH}" -alias "${KEY_ALIAS}" -storepass "${STORE_PASS}"   | grep -E "SHA1:|SHA256:"

echo ""
echo "=== Base64 for GitHub Secret ANDROID_KEYSTORE_BASE64 ==="
echo "Run locally when ready (do NOT paste into chat):"
echo "  base64 -w0 ${KEYSTORE_PATH}"
