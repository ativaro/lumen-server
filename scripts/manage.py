#!/usr/bin/env python3
# Manuell: benutzt die installierte Lumen-Version (Engine); Agenten starten es nicht in Prüfläufen.
import json
import os
from dotenv import dotenv_values
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

values = dotenv_values(ROOT / ".runtime/dev.env")
for key in ("LUMEN_SETUP_TOKEN", "LUMEN_SECRET_KEY"):
    if key in values:
        os.environ.setdefault(key, values[key])
os.environ.setdefault(
    "LUMEN_DATABASE_URL", f"postgresql://lumen:{values.get('LUMEN_DB_PASSWORD', '')}@127.0.0.1:18672/lumen"
)
os.environ.setdefault("LUMEN_ORIGIN", "http://127.0.0.1:18670")
os.environ.setdefault("LUMEN_COOKIE_SECURE", "false")
engine_version = json.loads((ROOT / "deploy/engine/upstream.json").read_text())["version"]
local_engine = Path.home() / ".local/share/lumen/engine" / engine_version / "opencode"
if local_engine.exists():
    os.environ.setdefault("LUMEN_OPENCODE_BIN", str(local_engine))
command = sys.argv[1] if len(sys.argv) > 1 else "serve"
binary = os.environ.get("LUMEN_RUST_TOOL_BINARY", str(ROOT / "rust/target/debug/lumen-backend"))
if command == "worker":
    os.execv(binary, [binary, "worker"])
elif command == "migrate":
    os.execv(binary, [binary, "migrate"])
elif command == "serve":
    # The native owner serves the API; the web development server proxies to it.
    os.environ.setdefault("LUMEN_RUST_LISTEN", "127.0.0.1:18671")
    os.execv(binary, [binary, "api"])
else:
    raise SystemExit("Use serve, worker or migrate")
