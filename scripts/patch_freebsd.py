"""Aplica patches FreeBSD na arvore do cloudflared. Uso: patch_freebsd.py <src>"""
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
for rel in ("diagnostic/network/collector_unix.go", "diagnostic/network/collector_unix_test.go"):
    p = root / rel
    if p.exists():
        t = p.read_text(encoding="utf-8")
        t = re.sub(r"//go:build darwin \|\| linux\b(?! \|\| freebsd)", "//go:build darwin || linux || freebsd", t)
        p.write_text(t, encoding="utf-8", newline="")
g = root / "cmd/cloudflared/generic_service.go"
t = g.read_text(encoding="utf-8")
if "createTokenFile" not in t:
    g.write_text(t + "\nvar createTokenFile = createTokenFileUnix\n", encoding="utf-8", newline="")
