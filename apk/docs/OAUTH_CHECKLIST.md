# Google Cloud OAuth 2.0 Checklist (Phase 1)

OAuth client creation requires the Google Cloud Console UI (not fully scriptable via `gcloud`).

## 1. OAuth Consent Screen
- User type: **External** (Testing mode works immediately for up to 100 test users — add your Gmail as a Test User).
- App name: `m4n Agent Valley`
- Scopes to add:
  - `openid`
  - `email`
  - `https://www.googleapis.com/auth/colaboratory`
  - `https://www.googleapis.com/auth/drive.appdata` *(Public edition)*
  - `https://www.googleapis.com/auth/drive` *(Personal edition only — keep restricted to your test account)*

## 2. Create 3 OAuth 2.0 Client IDs (APIs & Services → Credentials)
1. **Web application** *(used by Credential Manager server client ID)*
   - Name: `m4n-valley-web`
   - Copy Client ID → `OAUTH_WEB_CLIENT_ID`
2. **Android (Personal Edition)**
   - Package name: `com.m4n.agentvalley.personal`
   - SHA-1 fingerprint: paste SHA-1 printed by `scripts/create_keystore.sh`
   - Copy Client ID → `OAUTH_ANDROID_CLIENT_ID_PERSONAL`
3. **Android (GitHub Public Release Edition)**
   - Package name: `com.m4n.agentvalley`
   - SHA-1 fingerprint: paste SHA-1 printed by `scripts/create_keystore.sh` (or release keystore)
   - Copy Client ID → `OAUTH_ANDROID_CLIENT_ID_PUBLIC`

## 3. Colab API Quota Header
Every request to `https://colaboratory.googleapis.com/v1beta/...` must include:
```http
Authorization: Bearer <OAUTH_ACCESS_TOKEN>
x-goog-user-project: <GCP_PROJECT_ID>
```
`connectionInfo.token` expires after ~1 hour — Phase 2's `colabClient.ts` refreshes it automatically every **45 minutes**.
