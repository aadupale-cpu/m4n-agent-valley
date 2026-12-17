#!/usr/bin/env python3
"""Fails CI if any personal email, Drive ID, or hardcoded API key leaks into the public release."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BLOCKED_PATTERNS = [
    (r"aclizt09@gmail\.com", "personal email"),
    (r"1jyb9ksOvAhyH2T2Yq_6Vepn9sReaDDOf", "personal Drive folder ID"),
    (r"1Ih7OkttTfb0O0AcVIZnJinTqJ36Sb9p1", "personal Drive web folder ID"),
    (r"AIza[0-9A-Za-z_\-]{20,}", "hardcoded Google/Gemini API key"),
    (r"sk-[0-9A-Za-z_\-]{20,}", "hardcoded OpenAI/OpenRouter API key"),
    (r"nvapi-[0-9A-Za-z_\-]{20,}", "hardcoded NVIDIA API key"),
    (r"gsk_[0-9A-Za-z_\-]{20,}", "hardcoded Groq API key"),
]
SKIP_SUFFIXES = {".jks", ".keystore", ".zip", ".png", ".jpg", ".pdf", ".pyc"}

findings = []
for p in sorted(ROOT.rglob("*")):
    if not p.is_file() or "__pycache__" in p.parts or p.suffix.lower() in SKIP_SUFFIXES:
        continue
    if p.name == "audit_zero_coupling.py":
        continue
    text = p.read_text(encoding="utf-8", errors="ignore")
    for pat, label in BLOCKED_PATTERNS:
        if re.search(pat, text):
            findings.append(f"{p.relative_to(ROOT)}: matched {label}")

if findings:
    print("[FAIL] Zero-coupling audit caught:")
    for f in findings:
        print("  -", f)
    sys.exit(1)

print("[PASS] Zero personal emails, zero personal Drive IDs, zero hardcoded keys.")
