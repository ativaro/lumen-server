"""The backend's two secrets as fixtures see them: the account-config cipher derived from
LUMEN_SECRET_KEY and the separate service key file, plus the internal loopback address."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet

from database import connection


def cipher():
    """Provider and storage target configurations (`config_cipher` columns)."""
    key = os.environ.get("LUMEN_SECRET_KEY", "")
    if len(key) < 32:
        raise RuntimeError("LUMEN_SECRET_KEY fehlt oder ist zu kurz.")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def service_cipher():
    """Service connections and internal tickets; the native owner creates the file on first start."""
    path = Path(os.getenv("LUMEN_SERVICE_KEY_FILE", ".runtime/service-keys/key"))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(Fernet.generate_key())
                output.flush()
                os.fsync(output.fileno())
        return Fernet(path.read_bytes())


def base_url():
    return os.getenv('LUMEN_VAULT_CONNECTOR_URL', 'http://127.0.0.1:8090').rstrip('/')


def load_config(user_id):
    with connection() as db:
        row = db.execute("SELECT config_cipher FROM providers WHERE user_id=%s", (user_id,)).fetchone()
    return json.loads(cipher().decrypt(row["config_cipher"].encode())) if row else {}


def store_provider(user_id, cfg):
    """A saved AI connection as the native provider routes store it (an existing image model stays)."""
    with connection() as db:
        row = db.execute("SELECT config_cipher FROM providers WHERE user_id=%s FOR UPDATE", (user_id,)).fetchone()
        current = json.loads(cipher().decrypt(row["config_cipher"].encode())) if row else {}
        cfg = {key: value for key, value in cfg.items() if key not in ("vision", "vision_model")}
        if "vision" in current:
            cfg["vision"] = current["vision"]
        encrypted = cipher().encrypt(json.dumps(cfg).encode()).decode()
        db.execute("INSERT INTO providers(user_id,config_cipher) VALUES (%s,%s) ON CONFLICT(user_id) "
                   "DO UPDATE SET config_cipher=excluded.config_cipher,updated=now()", (user_id, encrypted))


def oauth_encrypt(value):
    """Stored provider OAuth tokens (inbox, calendar and contacts connections)."""
    return service_cipher().encrypt(json.dumps(value).encode()).decode()


def oauth_decrypt(value):
    return json.loads(service_cipher().decrypt(value.encode()))


def service_config(row):
    """The decrypted configuration of a stored service connection (`config_cipher`)."""
    return json.loads(service_cipher().decrypt(row["config_cipher"].encode()))


def ticket(task, ref, kind='vault-mcp'):
    """The internal MCP connector ticket a run presents for one service connection."""
    value = dict(purpose=kind, user_id=str(task['actor_id']), task_id=str(task['id']),
                 generation=task['generation'], connection_id=str(ref['id']), revision=ref['revision'])
    return service_cipher().encrypt(json.dumps(value).encode()).decode()
