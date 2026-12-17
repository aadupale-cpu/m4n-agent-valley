#!/usr/bin/env python3
"""Recomputes SHA256SUMS.txt for a staged release folder."""
import hashlib
import sys
from pathlib import Path

folder = Path(sys.argv[1] if len(sys.argv) > 1 else "release")
files = sorted(p for p in folder.iterdir() if p.is_file() and p.name != "SHA256SUMS.txt")
lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in files]
(folder / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"[OK] Wrote {len(lines)} checksums to {folder / 'SHA256SUMS.txt'}")
