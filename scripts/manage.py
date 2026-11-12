#!/usr/bin/env python3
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
local_engine = Path.home() / ".local/share/lumen/engine/1.18.34/opencode"
if local_engine.exists():
    os.environ.setdefault("LUMEN_OPENCODE_BIN", str(local_engine))
command = sys.argv[1] if len(sys.argv) > 1 else "serve"
if command == "worker":
    # The native worker owns clock and queues; it starts this interpreter for model-task bodies.
    binary = os.environ.get("LUMEN_RUST_TOOL_BINARY", str(ROOT / "rust/target/debug/lumen-backend"))
    os.environ.setdefault("LUMEN_EXECUTOR_PYTHON", sys.executable)
    os.execv(binary, [binary, "worker"])
elif command == "migrate":
    from server.db import migrate

    migrate()
elif command == "serve":
    import uvicorn

    uvicorn.run("server.app:app", host="127.0.0.1", port=18671, access_log=False)
else:
    raise SystemExit("Use serve, worker or migrate")
