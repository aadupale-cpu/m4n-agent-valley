# Changelog — m4n Agent Valley

## v16.0.0 (2026-12-17) — Warm Sumi-e Precision & Dual-Edition APK Release Pack

### Frontend & UX (`factory/web/valley_v16.html`)
- **Live Portrait ↔ Landscape OS Switching (Android APK & Desktop):** Portrait phones stay in the clean Mobile UI; rotating to Landscape (`>= 640px` wide) or opening on Desktop (`>= 901px`) live-switches seamlessly into **ValleyWM** (8 independent, resizable, draggable Windows 11-style app windows with 8-edge pointer resize, Snap Layouts, `@container` reflow, and full-width Taskbar).
- **Miswiring Fixes (Android + Desktop):** Fixed the `e-MAI-l` substring bug where clicking **Chat Mai** opened the Gmail webhook instead of **Ink Mai · Overseer & Supervisor Chat** (`#v17InkMaiDrawer`), fixed dead **AutoSim Research Lab** (`research`) opening + live sync + adaptive Washi/Void styling, and wired all 6 island buildings to `ValleyWM`.
- **Desktop-Only Macintosh OS View (`>= 901px`):** Full-screen live island wallpaper, slim frosted top menu bar (with live clock + Panel toggle), centered floating macOS Dock with smooth hover magnification, and draggable frosted-glass sidebar window with red/yellow/green traffic-light controls — mobile view (`<= 900px`) untouched and zero UI functions removed.
- **Frosted Glassmorphism Island:** Converted 2.5D island slabs to translucent frosted glass (`blur(26px) saturate(190%)` UI tokens) while keeping character sprites 100% opaque.
- **Symbolic Icon-Only UI:** Replaced noisy permanent text labels with bespoke inline Sumi-e & Kintsugi SVGs and hover + 420ms long-press tooltips.
- **Clickable 2.5D Buildings:** Wired all 6 island buildings (`Archive Pagoda`, `Build Forge`, `Dispatch Torii`, `Auditor Tower`, `Research Beacon`, `Kintsugi Bridge`) directly to their tools.
- **Idle Home-Building Patrol Fix:** Assigned each of the 5 agents its own distinct perimeter home building (`inkSpirit` → Dispatch Torii), keeping the center Kintsugi Bridge calm and uncluttered.
- **Mobile Navigation Fixes:** Eliminated clipped leftmost dock icons on 360px+ phones, removed the dark outer box behind top HUD controls, and kept the Island button always returning to the main island view.

### Backend & Reliability (`factory/`)
- **Persistent Cooldown Failover (`majorana_brain.py`):** Atomic `HOT/cooldowns.json` provider + per-model cooldowns; skips depleted sibling models mid-loop after HTTP 402/401/403/quota-429.
- **Role-Distributed Skills (`role_skills_manifest.json`):** 6 specialist roles loading 11 contextual skills live by `mtime`.
- **Autonomous AutoSim Lab (`autosim_engine.py`):** Bounded 1–20 iteration autonomous runs with plateau early-stopping, target-skill exit, and atomic `REPORT.md`.
- **Zero-API Handover & Real Explorer/Terminal (`app_v16.py`):** `POST /api/handover` snapshot endpoint, sandboxed `POST /api/terminal/exec`, and jailed `/api/files/{tree,read,write,delete,download}` endpoints.
- **Code Hygiene Audit:** Converted 66 silent `except: pass` blocks to structured debug logging; **0** bare/silent excepts, **0** hardcoded secrets, **22/22** JS blocks OK, **295** unique DOM IDs (**0** duplicates).

### Dual-Edition Android APK Scaffold (`apk/`)
- **Zero-Touch Public Edition (`public`):** Install APK → sign in with your own Google account → paste your own API key(s) → tap Launch. Runs 100% on your own Colab runtime + hidden `appDataFolder` with zero coupling to the author's accounts.
- **Personal Edition (`personal`):** Kept strictly private for AJ's existing visible `COLD` Drive workflow (never uploaded to public GitHub Releases).
- **CI & Integrity:** Added `audit_zero_coupling.py`, real `SHA256SUMS.txt` + `release_manifest.json`, `release-apk.yml`, `build-apk.yml`, and optional fallback notebook `Agent_Valley_Optional_Fallback.ipynb`.

### Documentation (`docs/`)
- **IMRaD Technical Report:** `docs/imrad/m4n_Agent_Valley_IMRaD_Paper.pdf` (4 pages).
- **Kid Guide (LATEST — 5th Edition):** `docs/kid_guide/m4n_Agent_Valley_Kid_Guide_5th_Edition_LATEST.pdf` (3 pages).
