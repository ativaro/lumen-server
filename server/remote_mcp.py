"""Task-time checks of personal remote MCP connections; the native owner saves and delegates them."""

from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException

from .content import personal_owner
from .db import connection
from . import service_access as broker

LIMIT = 16


def alias(identity):
    return "m_" + identity.hex[:12]


def endpoint(value, allow_plaintext):
    """The full endpoint is a secret; validation errors never reproduce it."""
    try:
        value.encode("ascii")
        parsed = urlsplit(value)
        if (len(value) > 4096 or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.fragment or "#" in value or "\\" in value
                or any(ord(c) <= 32 or ord(c) >= 127 for c in value)):
            raise ValueError()
        target = parsed.scheme + "://" + parsed.netloc
        origin = broker.origin(target, allow_http=allow_plaintext)
        broker.resolve(origin)
    except (ValueError, UnicodeError, OSError):
        raise HTTPException(400, "Bitte einen erlaubten Remote-MCP-Endpunkt angeben.")
    return target, parsed.port or (80 if parsed.scheme == "http" else 443)


def metadata(row, cfg):
    return {**{key: row[key] for key in ("id", "title", "origin", "revision")},
            "enabled": cfg["enabled"], "has_headers": bool(cfg["headers"]),
            "allow_tools": cfg["allow_tools"], "allow_plaintext": cfg["allow_plaintext"],
            "credential_source": "vault" if cfg.get("vault_ref") else "stored",
            "grant_expires": None,
            "project_ids": cfg.get("project_ids", []),
            "code_ids": cfg.get("code_ids", []), "routine_ids": cfg.get("routine_ids", []),
            "oauth": cfg.get('oauth',False), "oauth_ready": bool(cfg.get('oauth_data',{}).get('tokens')),
            "target_approval_required": row["origin"] not in broker.allowed_origins()}


def device_access(user):
    if user.get("device_id"):
        from .devices import require
        require(user, "services")


def connections(user):
    device_access(user)
    with connection(user["id"]) as db:
        rows = db.execute("SELECT * FROM service_access WHERE user_id=%s AND NOT revoked ORDER BY created",
                          (user["id"],)).fetchall()
    return [metadata(row, cfg) for row in rows if (cfg := broker.config(row)).get("kind") == "remote_mcp"]


def eligible(task):
    return not (task.get("_memory_learning") or (task.get("_native") or {}).get("learning")
                or task.get("project_run"))


def context_allowed(cfg, user):
    for field, context in (("project_ids", "_mcp_project_id"), ("code_ids", "_mcp_code_id"), ("routine_ids", "_mcp_routine_id")):
        if context in user and user[context] not in cfg.get(field, []):
            return False
    return True


def authority(db, task):
    from .code_block_agents import policy
    if policy(db,task):raise HTTPException(403,'Dieser Ablauf hat nur Zugriff auf die ausgewählten Lumen-Inhalte, nicht auf externe Dienstwerkzeuge.')
    from .service_tasks import guard
    if not eligible(task) or not task.get("id") or task.get("generation") is None:
        raise HTTPException(403, "Remote-MCP-Verbindungen sind für diesen Auftrag nicht freigegeben.")
    user = {"id": task["actor_id"]}
    current = guard(db, task["id"], user, task["generation"], ("running",))
    if (current["kind"] != "assistant" or current["target"] != "server"
            or not (current["tools_enabled"] or current.get("routine_id")) or current.get("service_refs")
            or any(str(current.get(k)) != str(task.get(k)) for k in ("actor_id", "data_owner", "tool_device_id"))
            or current["data_owner"] != personal_owner(user)
            or db.execute("SELECT 1 FROM project_runs WHERE task_id=%s", (current["id"],)).fetchone()):
        raise HTTPException(403, "Remote-MCP-Verbindungen sind nur für persönliche Aufträge freigegeben.")
    db.execute('SELECT lumen_lock_data_owner(%s,true)', (current['data_owner'],))
    code = db.execute("SELECT entry_id,mode FROM code_native_turns WHERE task_id=%s", (current["id"],)).fetchone()
    if code:
        from .code_project_access import task_origin
        if code["mode"] != "build" or not task_origin(db, current["id"]):
            raise HTTPException(403, "Planen erteilt keinen externen Dienstzugriff.")
        user["_mcp_code_id"] = str(code["entry_id"])
    elif task.get("_code_project"):
        raise HTTPException(403, "Die gespeicherte Code-Auftragsbindung fehlt.")
    if current.get("routine_id"):
        from .code_routine_runs import guard as routine_guard
        routine_guard(db, current)
        routine = db.execute("SELECT * FROM routines WHERE id=%s AND user_id=%s FOR SHARE", (current["routine_id"],user["id"])).fetchone()
        if (code or not routine or routine["kind"] != "assistant" or routine["data_owner"] != current["data_owner"]
                or routine["project_item_id"] or routine["watch_project"] or routine["service_refs"]):
            raise HTTPException(403, "Dieser Hintergrundkontext ist nicht für MCP freigegeben.")
        user["_mcp_routine_id"] = str(routine["id"])
    from . import project_chat
    scope = project_chat.lookup(db, current["id"])
    if scope:
        if code or current.get("routine_id"):
            raise HTTPException(403, "Widersprüchliche Auftragskontexte.")
        try:
            project = project_chat.current(db, scope)
        except HTTPException as error:
            if error.status_code not in (403, 404, 409):
                raise
            raise HTTPException(403, "Das Projekt ist nicht mehr für diesen Dienstzugriff freigegeben.") from None
        if project["archived"] or project["role"] not in ("manager", "editor"):
            raise HTTPException(403, "Dieses Projekt hat keinen freigegebenen Dienstzugriff.")
        user["_mcp_project_id"] = str(scope["project_id"])
    elif task.get("_project_chat"):
        raise HTTPException(403, "Der gespeicherte Projektkontext fehlt.")
    if current.get("tool_device_id"):
        from .devices import require
        user["device_id"] = current["tool_device_id"]
        require(user, "code" if code else "tasks")
        require(user, "services")
        if scope:
            require(user, "projects")
    return user


def checked(row, cfg):
    if row["revoked"] or cfg.get("kind") != "remote_mcp" or not cfg["enabled"] or cfg["allow_tools"] is not True:
        raise HTTPException(409, "Diese Remote-MCP-Verbindung ist nicht mehr freigegeben.")
    if cfg.get("vault_ref"):
        broker.resolve(broker.origin(row["origin"]))
        return None
    target, port = endpoint(cfg["url"], cfg["allow_plaintext"])
    if target != row["origin"]:
        raise HTTPException(409, "Die Zuordnung dieser Remote-MCP-Verbindung ist ungültig.")
    return port


def configuration(task):
    empty = dict(entries={}, refs=[], ports=[])
    if not eligible(task):
        return empty
    with connection(task["actor_id"]) as db:
        try:
            user = authority(db, task)
        except HTTPException as exc:
            if exc.status_code == 403:
                return empty
            raise
        rows = db.execute("SELECT * FROM service_access WHERE user_id=%s AND NOT revoked ORDER BY id",
                          (user["id"],)).fetchall()
    result = dict(entries={}, refs=[], ports=[])
    from .mcp_gateway import ready
    for row in rows:
        cfg = broker.config(row)
        if cfg.get("kind") != "remote_mcp" or not cfg["enabled"]:
            continue
        if not context_allowed(cfg, user):
            continue
        if row["data_owner"] != task["data_owner"] or alias(row["id"]) in result["entries"]:
            raise HTTPException(409, "Die persönliche Remote-MCP-Zuordnung ist ungültig.")
        ref = dict(id=str(row["id"]), revision=row["revision"], origin=row["origin"])
        checked(row, cfg)
        if cfg.get("vault_ref"):
            if not ready(task, ref):
                if user.get("_mcp_routine_id"):
                    raise HTTPException(409, "Die Vault-Sitzungsfreigabe dieser Routine ist abgelaufen oder fehlt.")
                continue
            entry = dict(type="remote", url="vault-mcp:"+str(row["id"]), headers={}, enabled=True, oauth=False)
        else:
            if cfg.get('oauth') and not cfg.get('oauth_data',{}).get('tokens'):
                continue
            entry = dict(type="remote", url="remote-mcp:"+str(row["id"]), headers={}, enabled=True, oauth=False)
        result["entries"][alias(row["id"])] = entry
        result["refs"].append(ref)
    if len(result["refs"]) > LIMIT:
        raise HTTPException(409, "Zu viele aktive Remote-MCP-Verbindungen.")
    return result


def routine_delegated(task):
    if (not task.get("routine_id") or not task.get("actor_id") or not task.get("id")
            or task.get("generation") is None or task.get("service_refs") or not eligible(task)):
        return False
    with connection(task["actor_id"]) as db:
        try:
            user = authority(db, task)
        except HTTPException:
            return False
        rows = db.execute("SELECT * FROM service_access WHERE user_id=%s AND NOT revoked", (user["id"],)).fetchall()
        return any((cfg := broker.config(row)).get("kind") == "remote_mcp" and cfg.get("enabled")
                   and context_allowed(cfg, user) for row in rows)



def check(task, refs):
    if not isinstance(refs, list) or len(refs) > LIMIT:
        raise HTTPException(409, "Ungültige Remote-MCP-Zuordnung.")
    if not refs:
        return
    delegated = []
    with connection(task["actor_id"]) as db:
        user = authority(db, task)
        seen = set()
        for ref in refs:
            try:
                identity = UUID(ref["id"])
                if (set(ref) != {"id", "revision", "origin"} or type(ref["revision"]) is not int
                        or ref["revision"] < 1 or identity in seen):
                    raise ValueError()
            except (TypeError, KeyError, ValueError, AttributeError):
                raise HTTPException(409, "Ungültige Remote-MCP-Zuordnung.")
            seen.add(identity)
            row = db.execute("SELECT * FROM service_access WHERE id=%s AND user_id=%s FOR SHARE",
                             (identity, user["id"])).fetchone()
            if (not row or row["data_owner"] != task["data_owner"]
                    or row["revision"] != ref["revision"] or row["origin"] != ref["origin"]):
                raise HTTPException(409, "Remote-MCP-Verbindung inzwischen geändert oder widerrufen.")
            cfg = broker.config(row)
            if not context_allowed(cfg, user):
                raise HTTPException(409, "Dieser Dienst ist für das aktuelle Projekt nicht mehr freigegeben.")
            checked(row, cfg)
            if cfg.get("vault_ref"):
                delegated.append(ref)
    from .mcp_gateway import ready
    if any(not ready(task, ref) for ref in delegated):
        raise HTTPException(409, "Die Vault-Sitzungsfreigabe wurde beendet.")
