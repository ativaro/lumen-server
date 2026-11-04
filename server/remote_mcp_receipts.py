"""Durable remote-call evidence; encrypted bounded results are never diagnostic events."""

import hashlib
import hmac
import json
import os
import re
from uuid import UUID, uuid5

from fastapi import HTTPException
from mcp.types import CallToolResult, JSONRPCError
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from .db import connection

CONTENT_LIMIT = 65536
KEY = "_remote_mcp"
_PRIVATE = {"auth", "authorization", "authentication", "headers", "cookie", "cookies", "password", "credentials",
            "secret", "token", "accesstoken", "refreshtoken", "apikey", "clientsecret"}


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
    if cfg.get("vault_ref"):
        from .vault_mcp import live
        live(row, cfg)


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


def public(row):
    meta = row.get("source_revisions", {}).get(KEY, {})
    tool = meta.get("tool", "")
    if not isinstance(tool, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", tool):
        tool = "tool"
    try:
        alias = "m_" + UUID(meta["id"]).hex[:12]
    except (ValueError, KeyError, TypeError):
        alias = "remote_mcp"
    return {**{key: row[key] for key in ("id", "state", "created", "finished")},
            "name": alias + "_" + tool, "source": "receipt",
            "uncertain": bool((row.get("result") or {}).get("uncertain")),
            "error": "MCP-Ausführung fehlgeschlagen oder Ausgang unklar." if row.get("error") else None}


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


def _content(value, limited, depth=0):
    if depth > 12:
        limited[0] = True
        return "[omitted: nesting limit]"
    if isinstance(value, dict):
        limited[0] |= len(value) > 200
        clean = {}
        for key, item in list(value.items())[:200]:
            name = re.sub(r"[^a-z]", "", key.lower())
            if name in _PRIVATE or name.endswith(("token", "secret", "password")) or key in ("_meta", "blob"):
                continue
            clean[key] = _content(item, limited, depth + 1)
        return clean
    if isinstance(value, list):
        limited[0] |= len(value) > 200
        return [_content(item, limited, depth + 1) for item in value[:200]]
    if isinstance(value, str):
        return re.sub(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/-]+=*", "[redacted credential]", value)
    return value


def _bounded(value):
    payload, omitted, limited = {}, 0, [False]
    if isinstance(value.get("structuredContent"), dict):
        payload["structuredContent"] = _content(value["structuredContent"], limited)
    content = []
    for item in value.get("content", []) if isinstance(value.get("content"), list) else []:
        if (isinstance(item, dict) and item.get("type") in ("text", "resource_link")
                and not str(item.get("uri", "")).lower().startswith("data:")):
            content.append(_content(item, limited))
        elif (isinstance(item, dict) and item.get("type") == "resource"
              and isinstance(item.get("resource"), dict) and isinstance(item["resource"].get("text"), str)):
            content.append(_content(item, limited))
        else:
            omitted += 1
    if content:
        payload["content"] = content
    raw = json.dumps(payload, ensure_ascii=False).encode()
    size = len(raw)
    if size > CONTENT_LIMIT:
        # A text excerpt keeps the limit explicit instead of presenting incomplete JSON as structured data.
        excerpt = raw[:CONTENT_LIMIT // 2].decode("utf-8", errors="ignore")
        raw = json.dumps({"truncated": True, "text": excerpt}, ensure_ascii=False).encode()
        while len(raw) > CONTENT_LIMIT:
            excerpt = excerpt[:len(excerpt) // 2]
            raw = json.dumps({"truncated": True, "text": excerpt}, ensure_ascii=False).encode()
    return raw, size, omitted, limited[0] or size > CONTENT_LIMIT


def start(task, ref, request):
    """Commit before IO. RPC retries and unresolved outcomes never execute again."""
    from .content import event

    params, rpc_id = request.get("params"), request.get("id")
    if (request.get("jsonrpc") != "2.0" or not isinstance(params, dict)
            or not isinstance(params.get("name"), str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", params["name"])
            or not isinstance(params.get("arguments", {}), dict)
            or type(rpc_id) not in (str, int) or len(str(rpc_id)) > 200):
        raise HTTPException(400, "Ungültiger MCP-Werkzeugaufruf.")
    meta = {key: ref[key] for key in ("id", "revision", "origin")}
    meta.update(generation=task["generation"], tool=params["name"])
    payload = json.dumps([params["name"], params.get("arguments", {})], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    meta["request_hash"] = hmac.new(os.environ["LUMEN_SECRET_KEY"].encode(),
                                    b"lumen-remote-mcp-request/v1\0" + payload.encode(), hashlib.sha256).hexdigest()
    identity = uuid5(UUID(str(task["id"])), json.dumps([ref["id"], rpc_id]))
    with connection(task["actor_id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(task["id"]),))
        _grant(db, task, ref)
        if db.execute("""SELECT 1 FROM assistant_tool_calls WHERE task_id=%s AND
                (id=%s OR (source_revisions->%s->>'id'=%s AND source_revisions->%s->>'request_hash'=%s AND
                 (state='started' OR result->>'uncertain'='true'))) LIMIT 1""",
                (task["id"], identity, KEY, ref["id"], KEY, meta["request_hash"])).fetchone():
            raise HTTPException(409, "MCP-Aufruf bereits belegt oder Ausgang unklar. Ergebnis zuerst prüfen; nicht wiederholen.")
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,source_revisions)
            VALUES(%s,%s,%s,%s,%s,%s,%s)""", (identity, task["id"], task["data_owner"], task["actor_id"],
            "remote_mcp." + ref["id"] + "." + params["name"], Jsonb({}), Jsonb({KEY: meta})))
        event(db, task["data_owner"], "task.changed", {"id": str(task["id"])})
    return Receipt(task, ref, identity, rpc_id)


class Receipt:
    def __init__(self, task, ref, identity, rpc_id):
        self.task, self.ref, self.id, self.rpc_id = task, ref, identity, rpc_id
        self.done = False

    def accept(self, value):
        if not isinstance(value, dict) or type(value.get("id")) is not type(self.rpc_id) or value.get("id") != self.rpc_id:
            return
        if value.get("jsonrpc") != "2.0" or ("result" in value) == ("error" in value):
            return
        body = value.get("result")
        if "error" in value:
            try:
                JSONRPCError.model_validate(value, strict=True)
            except ValidationError:
                return
            error = value["error"]
            rejected = type(error.get("code")) is int and error["code"] in (-32600, -32601, -32602)
            self.finish("error", uncertain=not rejected)
        elif (isinstance(body, dict) and type(body.get("isError", False)) is bool
              and (isinstance(body.get("content"), list) or isinstance(body.get("structuredContent"), dict))):
            try:
                CallToolResult.model_validate(body, strict=True)
            except ValidationError:
                return
            self.finish("error" if body.get("isError") else "success", body, uncertain=bool(body.get("isError")))

    def finish(self, status="uncertain", body=None, *, uncertain=None):
        if self.done:
            return
        from .content import event
        from .engine import cipher

        value = dict(status=status, uncertain=status == "uncertain" if uncertain is None else uncertain)
        with connection(self.task["actor_id"]) as db:
            if body is not None:
                try:
                    _grant(db, self.task, self.ref)
                except HTTPException:
                    body = None
                    value = dict(status="uncertain", uncertain=True)
            if body is not None:
                raw, size, omitted, truncated = _bounded(body)
                value.update(content_cipher=cipher().encrypt(raw).decode(), content_bytes=size,
                             truncated=truncated, omitted=omitted)
            db.execute("""UPDATE assistant_tool_calls SET result=%s,state=%s,error=%s,finished=now()
                WHERE id=%s AND task_id=%s AND actor_id=%s AND state='started'""",
                (Jsonb(value), "completed" if value["status"] == "success" else "failed",
                 None if value["status"] == "success" else "MCP-Ausführung fehlgeschlagen oder Ausgang unklar.",
                 self.id, self.task["id"], self.task["actor_id"]))
            event(db, self.task["data_owner"], "task.changed", {"id": str(self.task["id"])})
        self.done = True
