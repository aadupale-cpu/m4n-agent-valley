# m4n Agent Valley — Complete APK Scaffold (Phases 1–4)

**"Just handing a hammer."** Two cleanly separated editions:
- **`personal`:** Your daily driver wired directly to your existing visible `COLD` Drive workspace (`colab_agent_workspace/factory`).
- **`public`:** Zero-coupling GitHub release — users install the APK, sign in with **their own** Google account, paste **their own** API key(s), and run 100% on their own Colab runtime + private `appDataFolder`. Zero access to your notebook, Drive, or accounts.

## Quick Verification
```bash
python3 scripts/audit_zero_coupling.py
```
See `docs/PHASE4_RELEASE_AND_SMOKE_TEST.md` for publishing + the 6-point clean-phone smoke test.
