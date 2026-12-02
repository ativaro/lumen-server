"""Paired-device MCP tools called as functions, executed by the native endpoint's own tool path.

`lumen-backend paired-mcp-call` (debug builds only) authenticates the device bearer, checks the
arguments against the published schema and runs the tool exactly as `POST /mcp/` does, but answers
the plain value or the error's status and detail. The wire format is covered by test_rust_mcp_paired.

    context = caller.set(token_user(device["token"]))
    lumen_household_entries(archived=True)
"""
from contextvars import ContextVar
from datetime import date, datetime
import json
import os
from pathlib import Path
import subprocess
from uuid import UUID

from fastapi import HTTPException

from database import connection, database_url, digest, origin, DataOwner

caller = ContextVar("paired_device")
# Older tests set the bearer separately; the caller already carries the same key.
_bearer = ContextVar("paired_bearer")
CATALOGUE = {tool["name"]: tool for tool in json.loads(
    (Path(__file__).resolve().parents[1] / "rust/src/mcp_paired_catalogue.json").read_text())}


def token_user(token, backup=False):
    """The paired caller of a device key, as the endpoint resolves it (the key itself included)."""
    if not token or len(token) > 200:
        raise HTTPException(401, "Gerät nicht verbunden.")
    with connection() as db:
        row = db.execute(
            """SELECT u.id,u.name,d.id AS device_id,d.notification_cursor,d.capabilities,d.protocol,
            d.permissions_revision FROM users u JOIN devices d ON d.user_id=u.id WHERE u.active AND NOT d.revoked
            AND CASE WHEN %s THEN d.backup_hash ELSE d.token_hash END=%s""",
            (backup, digest(token)),
        ).fetchone()
    if not row:
        raise HTTPException(401, "Gerät nicht verbunden oder Zugriff beendet.")
    return {**row, "data_owner": DataOwner(row["id"]), "token": token}


def _plain(value):
    if isinstance(value, (UUID, datetime, date)):
        return value.isoformat() if not isinstance(value, UUID) else str(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def call(name, arguments, bearer=None):
    from native_worker import binary

    bearer = bearer or caller.get()["token"]
    env = {**os.environ, "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"])}
    env.setdefault("LUMEN_ORIGIN", origin())
    request = json.dumps(dict(bearer=bearer, name=name, arguments=_plain(arguments)))
    reply = json.loads(subprocess.run([str(binary()), "paired-mcp-call"], input=request.encode(),
                                      capture_output=True, env=env, check=True, timeout=600).stdout)
    if set(reply) == {"result"}:
        return reply["result"]
    raise HTTPException(reply["status"], reply["detail"])


def unwatched(function, *args, **kwargs):
    """A paired tool that would change something at once: nobody watches this access (the device token is held by every
    program on the computer), so it is refused with the way out, and nothing changed. Answers the refusal's text."""
    try:
        function(*args, **kwargs)
    except HTTPException as error:
        assert error.status_code == 403 and "Gerätezugang" in error.detail and "lumen_server_submit" in error.detail, error.detail
        return error.detail
    raise AssertionError("the call changed something although nobody watches")


def _tool(name):
    order = list(CATALOGUE[name]["inputSchema"].get("properties", {}))

    def function(*args, **kwargs):
        arguments = {**dict(zip(order, args)), **kwargs}
        return call(name, {key: value for key, value in arguments.items() if value is not None})

    function.__name__ = name
    return function


def __getattr__(name):
    if name in CATALOGUE:
        return _tool(name)
    raise AttributeError(name)
