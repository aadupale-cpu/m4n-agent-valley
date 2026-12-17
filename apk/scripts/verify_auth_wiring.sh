#!/usr/bin/env bash
set -euo pipefail

echo "=== Checking Preserved Google Auth & Android Orientation Wiring ==="
for f in ".env" "android/app/google-services.json" "android/app/src/main/res/values/strings.xml"; do
  if [[ -f "$f" ]]; then
    echo "[OK] Preserved existing auth/config file: $f"
  else
    echo "[WARN] Missing $f — copy from your existing working APK repo before assembling!"
  fi
done

MANIFEST="android/app/src/main/AndroidManifest.xml"
if [[ -f "$MANIFEST" ]]; then
  if grep -q "screenSize" "$MANIFEST" && grep -q "orientation" "$MANIFEST"; then
    echo "[OK] AndroidManifest.xml supports seamless Portrait <-> Landscape rotation without WebView reload."
  else
    echo "[ACTION] Add android:configChanges=\"orientation|keyboardHidden|keyboard|screenSize|smallestScreenSize|uiMode\" to MainActivity in $MANIFEST"
  fi
fi

if [[ -f "www/valley_v16.html" ]]; then
  grep -q "v16-win11-wm-script" www/valley_v16.html && echo "[OK] www/valley_v16.html includes live Portrait <-> Landscape ValleyWM."
  grep -q 'v17InkMaiDrawer' www/valley_v16.html && echo "[OK] www/valley_v16.html includes fixed Chat Mai (non-Gmail) wiring."
fi
