"""Durable remote-call evidence; encrypted bounded results are never diagnostic events."""

import json

from fastapi import HTTPException


CONTENT_LIMIT = 65536
KEY = "_remote_mcp"


def is_remote(row):
    return isinstance(row.get("source_revisions"), dict) and KEY in row["source_revisions"]


def _grant(db, task, ref):
    from . import remote_mcp, service_access

    user = remote_mcp.authority(db, task)
    row = db.execute("SELECT * FROM service_access WHERE id=%s AND user_id=%s FOR SHARE",
                     (ref["id"], user["id"])).fetchone()
    if (not row or row["revision"] != ref["revision"] or row["origin"] != ref["origin"]
            or row["data_owner"] != task["data_owner"]):
        raise HTTPException(409, "Die MCP-Verbindung wurde geändert oder widerrufen.")
    cfg = service_access.config(row)
    if not remote_mcp.context_allowed(cfg, user):
        raise HTTPException(403, "Dieser Kontext ist nicht mehr für die MCP-Verbindung freigegeben.")
    remote_mcp.checked(row, cfg)
    from .mcp_gateway import require
    require(task, ref, 'vault-mcp' if cfg.get('vault_ref') else 'remote-mcp')


def validate(db, task, row):
    """The caller authorizes the source conversation; the current run must still have the grant."""
    meta = row.get("source_revisions", {}).get(KEY)
    if (not isinstance(meta, dict) or set(meta) != {"id", "revision", "origin", "generation", "tool", "request_hash"}
            or type(meta["generation"]) is not int or type(meta["revision"]) is not int
            or str(row.get("actor_id")) != str(task["actor_id"])
            or row.get("data_owner") != task["data_owner"]):
        raise HTTPException(403, "Dieser MCP-Ausführungsbeleg ist nicht freigegeben.")
    _grant(db, task, meta)


def public_receipt(row):
    value = row.get("result") or {}
    return {key: value[key] for key in ("status", "uncertain", "truncated", "content_bytes", "omitted")
            if key in value}


def result(db, task, row):
    validate(db, task, row)
    value = public_receipt(row)
    encrypted = (row.get("result") or {}).get("content_cipher")
    if encrypted:
        from .engine import cipher
        raw = cipher().decrypt(encrypted.encode())
        if len(raw) > CONTENT_LIMIT:
            raise HTTPException(409, "Der MCP-Ausführungsbeleg überschreitet die Inhaltsgrenze.")
        value["content"] = json.loads(raw)
        value["untrusted_source"] = True
    return value
