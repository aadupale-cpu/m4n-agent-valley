# Phase 4 — Public Release & First-APK Smoke Test ("Hammer Model")

The public edition ships **zero connection** to your personal accounts: users download the tool, plug in **their own** Google account + **their own** API keys, and run 100% on their own Colab/Drive quota.

## Zero-Coupling Guarantee
- Zero personal emails, personal Drive folder IDs, or personal Colab notebook URLs inside the public release.
- Storage defaults to each user's private `appDataFolder` (zero Drive clutter).
- User API keys stay strictly in runtime RAM — never written to Drive or GitHub.
- `scripts/audit_zero_coupling.py` runs automatically on every CI release and fails the build if anything personal slips in.

## Publishing the First Public Release
1. Push this pack into a clean **public GitHub repo** (with the `public` flavor only).
2. Add GitHub Secrets for signing (`ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`).
3. Update `releaseBaseUrl` in `release/release_manifest.json` to your real `https://github.com/<owner>/<repo>/releases/download/v16.0.0`.
4. Tag and push `v16.0.0` — `.github/workflows/release-apk.yml` audits, builds, and attaches the APK + `SHA256SUMS.txt` + optional fallback notebook.

## 6-Point First-APK Smoke Test (Clean Android Phone)
| # | Check | Pass Criteria |
|---|---|---|
| 1 | Clean install | APK installs with no warning crash and opens `Agent Valley` onboarding |
| 2 | Own-account isolation | Signing in with a **different** Gmail creates its own `appDataFolder` and touches zero external Drives |
| 3 | Key injection | Pasting 1 valid API key launches Step 3 (`inject_keys`) cleanly; masked in logs |
| 4 | Auto-provision 1–7 | All 7 stepper rows turn green without opening Colab, Drive, or GitHub |
| 5 | Island & buildings | All 8 dock icons fit on 360px+ screens; idle agents rest at their assigned home buildings |
| 6 | Watchdog recovery | Dropping network triggers 3-strike notice and manual Restart reconnects cleanly |
