"""Personal, explicitly delegated remote MCP configuration for the stock engine client."""

import json
import re
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt
from psycopg.errors import InsufficientPrivilege, UniqueViolation

from .auth import current_user
from .content import personal_owner
from .db import connection
from . import service_access as broker

router = APIRouter(prefix="/api/services/mcp")
LIMIT = 16


def alias(identity):
    return "m_" + identity.hex[:12]


class RemoteConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: StrictInt = Field(default=0, ge=0)
    title: str = Field(min_length=1, max_length=100)
    url: SecretStr | None = Field(default=None, max_length=4096)
    headers: dict[str, SecretStr] | None = Field(default=None, max_length=16)
    enabled: StrictBool = True
    allow_plaintext: StrictBool | None = None
    allow_tools: StrictBool
    oauth: StrictBool | None = None


class ConnectionMetadata(BaseModel):
    id: UUID
    title: str
    origin: str
    revision: int
    enabled: bool
    has_headers: bool
    allow_tools: bool
    allow_plaintext: bool
    target_approval_required: bool
    credential_source: str = "stored"
    grant_expires: str | None = None
    project_ids: list[UUID] = Field(default_factory=list)
    code_ids: list[UUID] = Field(default_factory=list)
    routine_ids: list[UUID] = Field(default_factory=list)
    oauth: bool = False
    oauth_ready: bool = False


class ProjectDelegation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: StrictInt = Field(ge=1)
    project_ids: list[UUID] = Field(max_length=100)
    allow_tools: StrictBool = False


class ContextDelegation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: StrictInt = Field(ge=1)
    ids: list[UUID] = Field(max_length=100)
    allow_tools: StrictBool = False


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


def header_values(values):
    result, names = {}, set()
    reserved = {"host", "connection", "content-length", "transfer-encoding", "upgrade", "te", "trailer",
                "proxy-authorization", "proxy-authenticate", "keep-alive", "accept", "content-type",
                "mcp-session-id", "mcp-protocol-version", "last-event-id", "origin"}
    for name, secret in values.items():
        value = secret.get_secret_value() if isinstance(secret, SecretStr) else secret
        if (not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}", name)
                or name.lower() in names or name.lower() in reserved or not isinstance(value, str)
                or not 1 <= len(value) <= 4096 or any(ord(c) < 32 or ord(c) > 126 for c in value)):
            raise HTTPException(400, "Bitte gültige, eindeutige Authentifizierungsheader angeben.")
        names.add(name.lower())
        result[name] = value
    return result


def metadata(row, cfg):
    from .vault_mcp import expires
    return {**{key: row[key] for key in ("id", "title", "origin", "revision")},
            "enabled": cfg["enabled"], "has_headers": bool(cfg["headers"]),
            "allow_tools": cfg["allow_tools"], "allow_plaintext": cfg["allow_plaintext"],
            "credential_source": "vault" if cfg.get("vault_ref") else "stored",
            "grant_expires": expires(row,cfg) if cfg.get("vault_ref") else None,
            "project_ids": cfg.get("project_ids", []),
            "code_ids": cfg.get("code_ids", []), "routine_ids": cfg.get("routine_ids", []),
            "oauth": cfg.get('oauth',False), "oauth_ready": bool(cfg.get('oauth_data',{}).get('tokens')),
            "target_approval_required": row["origin"] not in broker.allowed_origins()}


def device_access(user):
    if user.get("device_id"):
        from .devices import require
        require(user, "services")


@router.get("", response_model=list[ConnectionMetadata])
def connections(user=Depends(current_user)):
    device_access(user)
    with connection(user["id"]) as db:
        rows = db.execute("SELECT * FROM service_access WHERE user_id=%s AND NOT revoked ORDER BY created",
                          (user["id"],)).fetchall()
    return [metadata(row, cfg) for row in rows if (cfg := broker.config(row)).get("kind") == "remote_mcp"]


@router.post("", response_model=ConnectionMetadata)
def save(body: RemoteConnection, user=Depends(current_user)):
    device_access(user)
    if body.allow_tools is not True:
        raise HTTPException(400, "Bitte die Verwendung aller Werkzeuge dieses Dienstes ausdrücklich erlauben.")
    try:
        with connection(user["id"]) as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(user["id"]),))
            old = db.execute("SELECT * FROM service_access WHERE id=%s FOR UPDATE", (body.id,)).fetchone()
            previous = broker.config(old) if old else {}
            if previous.get("vault_ref"):
                raise HTTPException(409, "Vault-Verbindungen werden ausschließlich im Tresor erneut freigegeben.")
            if previous and previous.get("kind") != "remote_mcp":
                raise HTTPException(409, "Dieser Dienstzugang hat einen anderen Verbindungstyp.")
            if (old and old["revision"] != body.revision) or (not old and body.revision):
                raise HTTPException(409, "Dienstzugang inzwischen geändert.")
            storage = personal_owner(user)
            if old and old["data_owner"] != storage:
                raise HTTPException(403, "Dieser Dienstzugang ist nicht persönlich zugeordnet.")
            url = body.url.get_secret_value() if body.url is not None else previous.get("url")
            if not url:
                raise HTTPException(400, "Bitte einen Remote-MCP-Endpunkt angeben.")
            # Inherit transport consent only for the same endpoint; a changed HTTP endpoint needs consent again.
            plaintext = body.allow_plaintext if body.allow_plaintext is not None else (
                previous.get("allow_plaintext", False) if previous.get("url") == url else False)
            target, _ = endpoint(url, plaintext)
            if old and target != old["origin"] and body.headers is None and previous["headers"]:
                raise HTTPException(400, "Bei geändertem Dienstziel bitte die Authentifizierungsheader erneut angeben.")
            headers = header_values(body.headers) if body.headers is not None else previous.get("headers", {})
            oauth = body.oauth if body.oauth is not None else previous.get('oauth',False)
            if oauth and (headers or plaintext):
                raise HTTPException(400,'OAuth benötigt HTTPS ohne eigene Authentifizierungsheader.')
            rows = db.execute("SELECT * FROM service_access WHERE user_id=%s AND NOT revoked AND id!=%s",
                              (user["id"], body.id)).fetchall()
            remote = [r for r in rows if broker.config(r).get("kind") == "remote_mcp"]
            if any(alias(r["id"]) == alias(body.id) for r in remote):
                raise HTTPException(409, "Bitte die Verbindung mit einer neuen Kennung anlegen.")
            if len(rows) >= 50 or (body.enabled and sum(broker.config(r).get("enabled") for r in remote) >= LIMIT):
                raise HTTPException(429, "Maximal 16 aktive Remote-MCP-Verbindungen und 50 Dienstzugänge.")
            cfg = dict(kind="remote_mcp", id=str(body.id), user_id=str(user["id"]), data_owner=str(storage),
                       revision=body.revision + 1, origin=target, url=url, headers=headers, enabled=body.enabled,
                       allow_tools=True, allow_plaintext=plaintext,
                       oauth=oauth,
                       oauth_data=previous.get('oauth_data',{}) if oauth and previous.get('url')==url else {},
                       **{key: previous.get(key, []) for key in ("project_ids", "code_ids", "routine_ids")})
            encrypted = broker.service_cipher().encrypt(json.dumps(cfg).encode()).decode()
            row = db.execute("""INSERT INTO service_access(id,user_id,data_owner,title,origin,config_cipher,revision)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET title=excluded.title,
                origin=excluded.origin,config_cipher=excluded.config_cipher,revision=excluded.revision,revoked=false
                RETURNING *""", (body.id, user["id"], storage, body.title, target, encrypted, cfg["revision"])).fetchone()
    except (UniqueViolation, InsufficientPrivilege):
        raise HTTPException(409, "Dieser Dienstzugang kann nicht geändert werden.")
    return metadata(row, cfg)


@router.put("/{identity}/projects", response_model=ConnectionMetadata)
def delegate_projects(identity: UUID, body: ProjectDelegation, user=Depends(current_user)):
    return delegate(identity, body.revision, body.project_ids, body.allow_tools, user, "projects")


@router.put("/{identity}/code", response_model=ConnectionMetadata)
def delegate_code(identity: UUID, body: ContextDelegation, user=Depends(current_user)):
    return delegate(identity, body.revision, body.ids, body.allow_tools, user, "code")


@router.put("/{identity}/routines", response_model=ConnectionMetadata)
def delegate_routines(identity: UUID, body: ContextDelegation, user=Depends(current_user)):
    return delegate(identity, body.revision, body.ids, body.allow_tools, user, "routines")


def delegate(identity, revision, identities, allow_tools, user, area):
    device_access(user)
    if identities and not allow_tools:
        raise HTTPException(400, "Bitte die Dienstwerkzeuge für den gewählten Kontext ausdrücklich freigeben.")
    if len(set(identities)) != len(identities):
        raise HTTPException(400, "Jeden Eintrag nur einmal auswählen.")
    if user.get("device_id"):
        from .devices import require
        require(user, "projects" if area == "projects" else "code")
    from .project_collections import project
    selected = sorted(str(value) for value in identities)
    field = {"projects": "project_ids", "code": "code_ids", "routines": "routine_ids"}[area]
    with connection(user["id"]) as db:
        # Context locks precede connection locks, as in the executing task.
        for context_id in selected:
            if area == "projects":
                if project(db, context_id, write=True)["archived"]:
                    raise HTTPException(409, "Archivierte Projekte erhalten keinen Dienstzugriff.")
            elif area == "code":
                from .code_project_access import entry
                entry(db, context_id, user)
            else:
                row = db.execute("SELECT * FROM routines WHERE id=%s AND user_id=%s FOR UPDATE", (context_id,user["id"])).fetchone()
                if (not row or row["data_owner"] != personal_owner(user) or row["kind"] != "assistant"
                        or row["project_item_id"] or row["watch_project"] or row["service_refs"]):
                    raise HTTPException(403, "Bitte eine eigene KI-Routine ohne feste HTTP-Dienstquellen auswählen.")
        row = db.execute("SELECT * FROM service_access WHERE id=%s AND user_id=%s AND NOT revoked FOR UPDATE",
                         (identity, user["id"])).fetchone()
        if not row:
            raise HTTPException(404, "Remote-MCP-Verbindung nicht gefunden.")
        cfg = broker.config(row)
        if cfg.get("kind") != "remote_mcp" or row["data_owner"] != personal_owner(user):
            raise HTTPException(403, "Diese Verbindung gehört nicht zum persönlichen Dienstzugang.")
        if row["revision"] != revision:
            raise HTTPException(409, "Diese Verbindung wurde inzwischen geändert.")
        changed = selected != cfg.get(field, [])
        if changed:
            cfg.update({field: selected, "revision": row["revision"] + 1})
            row = db.execute("UPDATE service_access SET config_cipher=%s,revision=%s WHERE id=%s RETURNING *",
                             (broker.service_cipher().encrypt(json.dumps(cfg).encode()).decode(), cfg["revision"], identity)).fetchone()
    if changed:
        from .vault_mcp import discard
        discard(identity)
    return metadata(row, cfg)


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
    from .vault_mcp import ready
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


async def forward(request, task, ref, validate):
    """Reuse the credential-hiding transport for a task's stored connection."""
    from starlette.concurrency import run_in_threadpool
    from .vault_mcp_transport import relay

    def credential():
        validate()
        with connection(task["actor_id"]) as db:
            user = authority(db, task)
            row = db.execute("SELECT * FROM service_access WHERE id=%s AND user_id=%s", (ref["id"],task["actor_id"])).fetchone()
            if (not row or row["revision"] != ref["revision"] or row["origin"] != ref["origin"]
                    or row["data_owner"] != task["data_owner"]):
                raise HTTPException(409, "Diese Dienstverbindung wurde inzwischen geändert.")
            cfg = broker.config(row)
            if not context_allowed(cfg, user):
                raise HTTPException(403, "Dieser Kontext ist nicht mehr für die MCP-Verbindung freigegeben.")
            checked(row, cfg)
            if cfg.get("vault_ref"):
                raise HTTPException(403, "Diese Verbindung benötigt den Vault-Connector.")
        return dict(url=cfg["url"], headers=cfg["headers"], allow_plaintext=cfg["allow_plaintext"],
                    grant_id="stored:"+ref["id"]+":"+str(ref["revision"]),
                    task_key=str(task["id"])+":"+str(task["generation"]), secrets=[], oauth=cfg.get('oauth',False))

    async def check_live():
        await run_in_threadpool(credential)

    value = await run_in_threadpool(credential)
    if value.pop('oauth'):
        from .mcp_oauth import headers
        value['headers']=await headers(ref['id'],{'id':task['actor_id']},ref['revision'])
        await check_live()
    from .remote_mcp_receipts import start
    return await relay(request, {**value, "check": check_live, "receipt": lambda payload: start(task, ref, payload)})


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
    from .vault_mcp import ready
    if any(not ready(task, ref) for ref in delegated):
        raise HTTPException(409, "Die Vault-Sitzungsfreigabe wurde beendet.")
