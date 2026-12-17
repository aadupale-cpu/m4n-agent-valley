# GitHub Public Release Onboarding — Cells 1–6 + One-Time Run

When users install the `public` APK (`com.m4n.agentvalley`), they see a guided wizard mapping 1-to-1 to this exact notebook structure so there's zero back-and-forth debugging:

1. **Cell 1 — Environment & GPU Check:** Detect GPU tier (Free T4 / Pro / Pro+ / Ultra), disk space on `/content/hot`, and Python version.
2. **Cell 2 — Storage Setup (`appDataFolder` or Optional Visible Drive):** Bind hidden `appDataFolder` via Drive REST v3 by default (zero Drive clutter), or mount visible `MyDrive/agent_valley` if toggled on.
3. **Cell 3 — Secrets & Provider Keys:** Load user-supplied API keys from Colab Secrets (`userdata.get`) with zero hardcoded keys; print masked preflight status only.
4. **Cell 4 — Pull Core Factory Stack:** Download `majorana_brain.py`, `autosim_engine.py`, `role_skills_manifest.json`, `app_v16.py`, and `valley_v16.html` from the pinned GitHub Release tag and verify SHA-256 checksums.
5. **Cell 5 — Health & Route Self-Test:** Run `py_compile`, verify `HOT/cooldowns.json` write permissions, confirm zero missing routes, and run a 1-second dry check.
6. **Cell 6 — Register Watchdog Heartbeat:** Save initial runtime metadata + checkpoint schedule so the APK watchdog can detect idle disconnects (~90m Free / 12–24h caps) and offer 1-tap restart.
7. **One-Time Run Cell (After Setup):** Launch `app_v16.py` detached, expose the secure Colab proxy URL, and hand control straight back to the APK WebView.
