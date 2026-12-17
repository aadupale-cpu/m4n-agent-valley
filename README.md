# m4n Agent Valley 🏯

A mobile-first, frosted-glass coding-agent sanctuary that runs on **your own** Google Colab GPU runtime — with persistent multi-provider failover, an autonomous scientific research lab (`AutoSim`), a real file explorer & sandboxed terminal, and a **zero-touch Android APK** wrapper.

> **Latest Visual Guide:** [`docs/kid_guide/m4n_Agent_Valley_Kid_Guide_5th_Edition_LATEST.pdf`](docs/kid_guide/m4n_Agent_Valley_Kid_Guide_5th_Edition_LATEST.pdf) *(5th Edition — LATEST)*  
> **Technical Report (IMRaD):** [`docs/imrad/m4n_Agent_Valley_IMRaD_Paper.pdf`](docs/imrad/m4n_Agent_Valley_IMRaD_Paper.pdf)  
> **Changelog:** [`CHANGELOG.md`](CHANGELOG.md)

---

## Quick Start (End Users — "Just a Hammer")

You do **not** need to touch Google Drive, clone GitHub, or keep a Colab tab open:
1. Download and install the latest **`agent-valley-public-release.apk`** from GitHub Releases.
2. Sign in with **your own** Google account.
3. Paste at least **1 API key** (Gemini, OpenRouter, NVIDIA, or Groq). Keys stay strictly in runtime RAM — never uploaded to Drive or GitHub.
4. Tap **Auto-Setup & Launch Valley**. The app automatically sets up your private `appDataFolder`, provisions your own Colab runtime, fetches the pinned stack, runs a self-test, arms the watchdog heartbeat, and opens the floating glass island.

*Zero connection to the author's personal Drive, notebooks, or accounts — everything runs 100% under your own quota.*

---

## Developer Setup (Building Both Flavors)

```bash
# 1. Verify factory files & zero-coupling rules
python3 apk/scripts/audit_zero_coupling.py
python3 -m py_compile factory/majorana_brain.py factory/autosim_engine.py factory/app_v16.py

# 2. Sync the live island UI into the Capacitor web bundle
cd apk
./scripts/sync_valley_web.sh ../factory/web/valley_v16.html

# 3. Create your own release signing keystore (once — never commit *.jks)
./scripts/create_keystore.sh

# 4. Prepare & build either flavor (requires Node 20, Java 17, Android SDK)
npm ci
./scripts/build_flavor.sh public    # public release edition
# ./scripts/build_flavor.sh personal # private edition (never publish to GitHub Releases)
npx cap sync android
cd android && ./gradlew assembleRelease
```

For full Google Cloud API setup & OAuth client checklists, see [`docs/OAUTH_CHECKLIST.md`](docs/OAUTH_CHECKLIST.md) and [`docs/PHASE4_RELEASE_AND_SMOKE_TEST.md`](docs/PHASE4_RELEASE_AND_SMOKE_TEST.md).

---

## Why I Built This

Cloud notebook coding agents kept dying mid-run: idle disconnects, HTTP 402 billing failures burning through sibling models, silent `except: pass` bugs, and cluttered mobile web UIs full of overlapping toolbars. I wanted a calm, pocket-sized sanctuary where I could tap one button on my phone, see my agents waiting neatly at their own buildings, inspect real files, run experiments, and never babysit a Colab browser tab — and I wanted other solo developers to grab the same tool cleanly without wrestling with my setup.

---

## Who I Am

I'm **AJ** — a no-code / AI-assisted developer building under the **`<m4n`** brand. I ship indie games, farm management software, mobile-first developer utilities, and reproducible STEM QA tools.

- **Portfolio:** [github.com/aadupale-cpu/ajad.portfolio.26](https://github.com/aadupale-cpu/ajad.portfolio.26)
- **GitHub:** [github.com/aadupale-cpu](https://github.com/aadupale-cpu)
- **Public Contact:** [ajadupale@gmail.com](mailto:ajadupale@gmail.com)
