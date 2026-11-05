"""Inbox authorization-code flow. Provider tokens stay encrypted on the server."""

import base64
import hashlib
import json
import os
import re
import secrets
import time
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from .auth import current_user
from .content import personal_owner
from .db import connection
from .identity import digest
from .service_access import service_cipher

router = APIRouter(prefix="/api/inbox/oauth")
Provider = Literal["google", "microsoft"]
CONTACT_SCOPE="openid email https://www.googleapis.com/auth/contacts.readonly"
CALENDAR_SCOPES={
    'google':'openid email https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.calendarlist.readonly',
    'microsoft':'openid email profile offline_access https://graph.microsoft.com/Calendars.ReadWrite',
}


def requested_scope(provider,purpose='mail'):
    return CONTACT_SCOPE if purpose=='contacts' else CALENDAR_SCOPES[provider] if purpose=='calendar' else PROVIDERS[provider]['scope']
PROVIDERS = {
    "google": {
        "authorization": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "jwks": "https://www.googleapis.com/oauth2/v3/certs",
        "scope": "openid email https://mail.google.com/",
        "imap": ("imap.gmail.com", 993, "ssl"),
        "smtp": ("smtp.gmail.com", 465, "ssl"),
    },
    "microsoft": {
        "authorization": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
        "token": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        "jwks": "https://login.microsoftonline.com/common/discovery/v2.0/keys",
        "scope": "openid email profile offline_access https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send",
        "imap": ("outlook.office365.com", 993, "ssl"),
        "smtp": ("smtp.office365.com", 587, "starttls"),
    },
}


def destination(provider, protocol, subject):
    if (
        provider == "microsoft"
        and protocol == "smtp"
        and subject.startswith("9188040d-6c67-4c5b-b112-36a304b66dad:")
    ):
        return "smtp-mail.outlook.com", 587, "starttls"
    return PROVIDERS[provider][protocol]


def registration(provider):
    prefix = "LUMEN_INBOX_" + provider.upper()
    client = os.getenv(prefix + "_CLIENT_ID", "").strip()
    secret = os.getenv(prefix + "_CLIENT_SECRET", "")
    tenant = os.getenv("LUMEN_INBOX_MICROSOFT_TENANT", "common") if provider == "microsoft" else "common"
    if tenant not in ("common", "consumers", "organizations"):
        try:
            tenant = str(UUID(tenant))
        except ValueError:
            raise HTTPException(503, "Microsoft-Registrierung prüfen.") from None
    if not client or not secret:
        raise HTTPException(503, "Die Serververwaltung muss zuerst die Anbieter-Anwendung registrieren.")
    return client, secret, tenant


def callback_url(provider):
    return (
        os.environ.get("LUMEN_ORIGIN", "https://localhost:18443").rstrip("/")
        + "/api/inbox/oauth/callback/"
        + provider
    )


def encrypt(value):
    return service_cipher().encrypt(json.dumps(value).encode()).decode()


def decrypt(value):
    try:
        return json.loads(service_cipher().decrypt(value.encode()))
    except Exception:
        raise HTTPException(
            423, "Gespeicherten Anbieterzugang mit dem Serverschlüssel wiederherstellen."
        ) from None


def provider_json(url, data=None):
    # All destinations are constants above; no caller URL, redirects, proxy environment or protocol logging.
    with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
        with client.stream("POST" if data else "GET", url, data=data) as response:
            if response.status_code != 200:
                raise ValueError("Provider request rejected")
            content = bytearray()
            for part in response.iter_bytes():
                content.extend(part)
                if len(content) > 128 * 1024:
                    raise ValueError("Provider response too large")
    value = json.loads(content)
    if not isinstance(value, dict):
        raise ValueError("Invalid provider response")
    return value


class IncompleteMailConsent(ValueError):
    pass


def token_request(provider, body, *, contacts=False,purpose='mail'):
    client, secret, tenant = registration(provider)
    value = provider_json(
        PROVIDERS[provider]["token"].format(tenant=tenant),
        {
            "client_id": client,
            "client_secret": secret,
            **body,
        },
    )
    # OAuth permits omitted scope only when it is unchanged from the request.
    if "scope" in value:
        scope = value["scope"]
        required = set(requested_scope(provider,'contacts' if contacts else purpose).split()) - {"openid", "email", "profile", "offline_access"}
        granted=scope.split() if isinstance(scope,str) else []
        if provider=='microsoft' and purpose=='calendar':
            granted += ['https://graph.microsoft.com/'+part for part in granted if part=='Calendars.ReadWrite']
        if not isinstance(scope, str) or not required.issubset(granted):
            raise IncompleteMailConsent()
    return value


def token_values(value, old=None):
    access, refresh = value.get("access_token"), value.get("refresh_token", (old or {}).get("refresh_token"))
    lifetime = value.get("expires_in")
    if (
        value.get("token_type", "").lower() != "bearer"
        or not isinstance(access, str)
        or not isinstance(refresh, str)
        or not access
        or not refresh
        or len(access) > 32768
        or len(refresh) > 32768
        or any(c in access + refresh for c in "\r\n\0")
        or type(lifetime) is not int
        or not 60 <= lifetime <= 86400
    ):
        raise ValueError("Invalid provider credentials")
    return {"access_token": access, "refresh_token": refresh, "expires_at": time.time() + lifetime}


def verified_identity(provider, value, nonce):
    client, _, tenant = registration(provider)
    encoded = value.get("id_token", "")
    if not isinstance(encoded, str) or len(encoded) > 32768:
        raise ValueError("Invalid identity token")
    header = jwt.get_unverified_header(encoded)
    if header.get("alg") != "RS256":
        raise ValueError("Invalid identity signature algorithm")
    keys = provider_json(PROVIDERS[provider]["jwks"]).get("keys", [])
    if not isinstance(keys, list) or len(keys) > 100:
        raise ValueError("Invalid identity keys")
    matches = [key for key in keys if key.get("kid") == header.get("kid") and key.get("kty") == "RSA"]
    if len(matches) != 1:
        raise ValueError("Invalid identity key")
    claims = jwt.decode(
        encoded,
        jwt.PyJWK.from_dict(matches[0]).key,
        algorithms=["RS256"],
        audience=client,
        options={"require": ["exp", "iat", "iss", "sub", "nonce"]},
    )
    if claims.get("azp", client) != client:
        raise ValueError("Invalid authorized party")
    if not secrets.compare_digest(str(claims["nonce"]), nonce):
        raise ValueError("Identity nonce mismatch")
    if provider == "google":
        if (
            claims["iss"] not in ("https://accounts.google.com", "accounts.google.com")
            or claims.get("email_verified") is not True
        ):
            raise ValueError("Unverified Google identity")
        address = claims.get("email", "")
        subject = claims["sub"]
    else:
        tid = str(UUID(claims.get("tid", "")))
        if claims["iss"] != "https://login.microsoftonline.com/" + tid + "/v2.0":
            raise ValueError("Invalid Microsoft issuer")
        if tenant not in ("common", "consumers", "organizations") and tenant != tid:
            raise ValueError("Invalid Microsoft tenant")
        consumer = tid == "9188040d-6c67-4c5b-b112-36a304b66dad"
        if (tenant == "consumers" and not consumer) or (tenant == "organizations" and consumer):
            raise ValueError("Invalid Microsoft account type")
        address = claims.get("preferred_username") or claims.get("email", "")
        subject = tid + ":" + claims["sub"]
    from .inbox import email_address

    email_address(address)
    if not isinstance(subject, str) or not 1 <= len(subject) <= 500:
        raise ValueError("Invalid provider subject")
    return address.lower(), subject


class Begin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID | None = None
    purpose: Literal["mail","contacts","calendar"]="mail"
    calendar_id:UUID|None=None


@router.get("/providers")
def providers(user=Depends(current_user)):
    from .inbox import scoped

    scoped(user)
    result = []
    for provider in PROVIDERS:
        try:
            registration(provider)
            configured = True
        except HTTPException:
            configured = False
        result.append({"id": provider, "configured": configured, "redirect_uri": callback_url(provider)})
    return result


@router.post("/{provider}/start")
def start(provider: Provider, body: Begin, user=Depends(current_user)):
    from .inbox import owned, task_lock

    if body.purpose=='contacts' and (provider!='google' or not body.account_id):
        raise HTTPException(422,'Kontakte benötigen ein bereits verbundenes Google-Postfach.')
    if body.calendar_id and body.purpose!='calendar' or body.account_id and body.purpose=='calendar':
        raise HTTPException(422,'Mail- und Kalenderfreigaben getrennt verbinden.')
    client, _, _ = registration(provider)
    identity, state, verifier, nonce = (
        uuid4(),
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(48),
        secrets.token_urlsafe(32),
    )
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail-oauth:" + str(user["id"]),))
        db.execute("DELETE FROM inbox_oauth_flows WHERE expires<now()")
        if db.execute("SELECT count(*) n FROM inbox_oauth_flows").fetchone()["n"] >= 20:
            raise HTTPException(429, "Zu viele Anmeldeversuche. Bitte später erneut versuchen.")
        row = owned(db, body.account_id, user) if body.account_id else None
        calendar=None
        if body.calendar_id:
            from .calendar import owned as calendar_owned
            calendar=calendar_owned(db,body.calendar_id,user)
            if calendar['provider']!=provider:
                raise HTTPException(409,'Dieser Kalenderzugang verwendet einen anderen Anbieter.')
        if row and row["auth_provider"] != provider:
            raise HTTPException(409, "Dieses Konto verwendet eine andere Anmeldemethode.")
        db.execute(
            """INSERT INTO inbox_oauth_flows(id,user_id,requester_session,provider,state_hash,account_id,account_revision,config_cipher)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                identity,
                user["id"],
                digest(user["csrf"]),
                provider,
                digest(state),
                body.account_id,
                row["revision"] if row else None,
                encrypt({"verifier": verifier, "nonce": nonce, "client_id": client,"purpose":body.purpose,"app_return":bool(user.get("device_id")),**({'calendar_id':str(body.calendar_id) if body.calendar_id else None,'calendar_revision':calendar['revision'] if calendar else None} if body.purpose=='calendar' else {})}),
            ),
        )
    return {"id": identity, "launch_url": callback_url(provider).split("/callback/")[0] + "/launch/" + state}


@router.get("/launch/{ticket}")
def launch(ticket: str):
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket):
        raise HTTPException(404, "Anmeldung nicht gefunden.")
    with connection() as db:
        row = db.execute(
            """SELECT * FROM inbox_oauth_flows WHERE state_hash=%s AND state='pending'
            AND expires>now() FOR UPDATE""",
            (digest(ticket),),
        ).fetchone()
        if not row:
            raise HTTPException(410, "Diese Anmeldung ist abgelaufen oder bereits geöffnet.")
        cfg = decrypt(row["config_cipher"])
        client, _, tenant = registration(row["provider"])
        if cfg["client_id"] != client:
            raise HTTPException(409, "Anbieter-Registrierung wurde geändert. Neu beginnen.")
        params = {
            "client_id": client,
            "response_type": "code",
            "redirect_uri": callback_url(row["provider"]),
            "scope": requested_scope(row['provider'],cfg.get('purpose','mail')),
            "state": ticket,
            "nonce": cfg["nonce"],
            "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(cfg["verifier"].encode()).digest())
            .rstrip(b"=")
            .decode(),
            "code_challenge_method": "S256",
            "prompt": "consent" if row["provider"] == "google" else "select_account",
        }
        if row["provider"] == "google":
            params["access_type"] = "offline"
        db.execute("UPDATE inbox_oauth_flows SET state='launched' WHERE id=%s", (row["id"],))
        return RedirectResponse(
            PROVIDERS[row["provider"]]["authorization"].format(tenant=tenant) + "?" + urlencode(params),
            status_code=303,
        )


@router.get("/callback/{provider}")
def callback(provider: Provider, request: Request):
    query = request.query_params
    request.scope["query_string"] = b""  # Uvicorn access logs must not retain authorization codes.
    state, code = query.get("state", ""), query.get("code", "")
    failure = "Anmeldung nicht abgeschlossen. Kehre zu Lumen Inbox zurück und starte sie erneut."
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", state):
        with connection() as db:
            row = db.execute(
                """SELECT * FROM inbox_oauth_flows WHERE state_hash=%s AND provider=%s
                AND state='launched' AND expires>now() FOR UPDATE""",
                (digest(state), provider),
            ).fetchone()
            if row:
                purpose='mail'
                try:
                    if (
                        not code
                        or len(code) > 8192
                        or query.get("error")
                        or len(query.getlist("code")) != 1
                        or len(query.getlist("state")) != 1
                    ):
                        raise ValueError("Authorization declined")
                    cfg = decrypt(row["config_cipher"])
                    purpose=cfg.get("purpose","mail")
                    if cfg["client_id"] != registration(provider)[0]:
                        raise ValueError("Registration changed")
                    value = token_request(
                        provider,
                        {
                            "grant_type": "authorization_code",
                            "code": code,
                            "redirect_uri": callback_url(provider),
                            "code_verifier": cfg["verifier"],
                        },
                        **({"contacts":True} if cfg.get('purpose')=='contacts' else {}),
                        **({'purpose':'calendar'} if cfg.get('purpose')=='calendar' else {}),
                    )
                    address, subject = verified_identity(provider, value, cfg["nonce"])
                    credentials = {
                        **token_values(value),
                        "address": address,
                        "subject": subject,
                        "client_id": cfg["client_id"],
                        "purpose":cfg.get("purpose","mail"),
                        **({key:cfg.get(key) for key in ('calendar_id','calendar_revision')} if purpose=='calendar' else {}),
                    }
                    db.execute(
                        "UPDATE inbox_oauth_flows SET state='ready',config_cipher=%s WHERE id=%s",
                        (encrypt(credentials), row["id"]),
                    )
                    # Navigate only after verification; both destinations contain no OAuth parameters.
                    destination = "/api/inbox/oauth/returned" if cfg.get('app_return') else RETURN_TO_INBOX
                    return RedirectResponse(destination, status_code=303, headers=RETURN_HEADERS)
                except Exception as error:
                    if isinstance(error, IncompleteMailConsent):
                        failure = 'Kalenderzugriff fehlt. Kalenderverbindung erneut starten und die Kalenderfreigabe beim Anbieter prüfen.' if purpose=='calendar' else "Kontaktzugriff fehlt. Starte die Kontaktverbindung erneut und erlaube den Lesezugriff auf Google-Kontakte." if purpose=='contacts' else "Postfachzugriff fehlt. Starte die Anmeldung in Lumen Inbox erneut und erlaube beim Anbieter den Zugriff auf deine E-Mails."
                    db.execute(
                        "UPDATE inbox_oauth_flows SET state='failed',config_cipher='' WHERE id=%s",
                        (row["id"],),
                    )
    return return_page(failure)


RETURN_TO_INBOX = "/?app=inbox&area=accounts&oauth=review"
RETURN_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def return_page(message):
    return HTMLResponse(
        "<!doctype html><html lang=de><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>Lumen Inbox</title><main><h1>Lumen Inbox</h1><p>" + message +
        "</p><p>In der Desktop- oder Mobil-App öffne Lumen Inbox → Konten.</p>"
        '<a href="/?app=inbox&amp;area=accounts&amp;oauth=review">Lumen Inbox im Browser öffnen</a></main></html>',
        headers={**RETURN_HEADERS, "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"},
    )


@router.get("/returned")
def returned():
    return return_page("Der Anbieter hat die Anmeldung bestätigt. Schließe diesen Browser-Tab. "
                       "In deiner Lumen-App steht unter Konten die Bestätigung für die erkannte Adresse bereit.")


def own_flow(db, identity, user):
    from .inbox import task_lock

    task_lock(db, user)
    row = db.execute(
        "SELECT * FROM inbox_oauth_flows WHERE id=%s AND user_id=%s FOR UPDATE", (identity, user["id"])
    ).fetchone()
    if not row or not secrets.compare_digest(row["requester_session"], digest(user["csrf"])):
        raise HTTPException(404, "Anmeldung nicht gefunden.")
    if db.execute("SELECT %s<now() expired", (row["expires"],)).fetchone()["expired"]:
        raise HTTPException(410, "Anmeldung abgelaufen. Bitte neu beginnen.")
    return row


def flow_status(row):
    cfg = decrypt(row['config_cipher']) if row['state'] in ('ready','complete') and row['config_cipher'] else {}
    return {
        "id": row["id"], "provider": row["provider"], "state": row["state"], "account_id": row["account_id"],
        **({'purpose':cfg.get('purpose','mail'),'calendar_id':cfg.get('calendar_id')} if cfg else {}),
        "address": cfg["address"] if row["state"] == "ready" else "",
    }


@router.get("/ready")
def ready(user=Depends(current_user)):
    from .inbox import task_lock
    from fastapi.encoders import jsonable_encoder
    with connection(user["id"]) as db:
        task_lock(db, user)
        rows = db.execute("""SELECT * FROM inbox_oauth_flows WHERE user_id=%s AND requester_session=%s
            AND state='ready' AND expires>now() ORDER BY created DESC,id""",
            (user['id'],digest(user['csrf']))).fetchall()
        return JSONResponse(jsonable_encoder([flow_status(row) for row in rows]),headers=RETURN_HEADERS)


@router.get("/flows/{identity}")
def status(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        return flow_status(own_flow(db,identity,user))


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=100)
    store_credentials: Literal[True]


@router.post("/flows/{identity}/confirm")
def confirm(identity: UUID, body: Confirm, user=Depends(current_user)):
    from .inbox import owned, public, task_lock

    if not body.title.strip():
        raise HTTPException(422, "Kontoname erforderlich.")
    # Mail destinations are fixed by the configured provider, never by callback input.
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail:" + str(user["id"]),))
        row = own_flow(db, identity, user)
        if row['config_cipher'] and decrypt(row['config_cipher']).get('purpose')=='calendar':
            from .calendar_oauth import connect
            return connect(db,row,user,body,decrypt(row['config_cipher']))
        if row["state"] == "complete":
            return public(owned(db, row["account_id"], user))
        if row["state"] != "ready":
            raise HTTPException(409, "Anmeldung zuerst abschließen.")
        cfg = decrypt(row["config_cipher"])
        if cfg["client_id"] != registration(row["provider"])[0]:
            raise HTTPException(409, "Anbieter-Registrierung wurde geändert. Neu beginnen.")
        account_id, owner = row["account_id"] or uuid4(), personal_owner(user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail-account-edit:" + str(account_id),)
        )
        existing = owned(db, account_id, user) if row["account_id"] else None
        if existing and (
            existing["revision"] != row["account_revision"]
            or existing["oauth_subject"] != cfg["subject"]
            or existing["address"].lower() != cfg["address"]
        ):
            raise HTTPException(409, "Konto geändert oder anderes Anbieterkonto gewählt. Bitte neu beginnen.")
        if cfg.get('purpose')=='contacts':
            from .inbox_provider_contacts import connect
            connect(db,existing,user,cfg)
            db.execute("UPDATE inbox_oauth_flows SET state='complete',config_cipher='' WHERE id=%s",(identity,))
            return public(existing)
        duplicate = db.execute(
            """SELECT id FROM mail_accounts WHERE user_id=%s AND auth_provider=%s
            AND oauth_subject=%s AND NOT revoked AND id<>%s""",
            (user["id"], row["provider"], cfg["subject"], account_id),
        ).fetchone()
        if duplicate:
            raise HTTPException(
                409,
                "Dieses Anbieterkonto ist schon verbunden. In der Kontenübersicht Wiederverbinden wählen.",
            )
        if (
            not existing
            and db.execute("SELECT count(*) n FROM mail_accounts WHERE NOT revoked").fetchone()["n"] >= 10
        ):
            raise HTTPException(409, "Maximal zehn Mailkonten.")
        targets = {}
        # Global destination catalogue is maintained only from the registered provider's constants.
        with connection() as catalog:
            for protocol in ("imap", "smtp"):
                host, port, tls = destination(row["provider"], protocol, cfg["subject"])
                destination_row = catalog.execute(
                    """INSERT INTO mail_targets(id,host,port,protocol,tls) VALUES(%s,%s,%s,%s,%s)
                    ON CONFLICT(host,port,protocol,tls) DO NOTHING RETURNING id""",
                    (uuid4(), host, port, protocol, tls),
                ).fetchone()
                if not destination_row:
                    destination_row = catalog.execute(
                        "SELECT id FROM mail_targets WHERE host=%s AND port=%s AND protocol=%s AND tls=%s AND NOT revoked",
                        (host, port, protocol, tls),
                    ).fetchone()
                if not destination_row:
                    raise HTTPException(403, "Der Anbieter-Server wurde von der Administration gesperrt.")
                targets[protocol + "_target"] = destination_row["id"]
        bound = {
            "id": str(account_id),
            "user_id": str(user["id"]),
            "data_owner": str(owner),
            "address": cfg["address"],
            **{k: str(v) for k, v in targets.items()},
            "username": cfg["address"],
            "password": "",
            "auth_provider": row["provider"],
        }
        if existing:
            changed = db.execute(
                """UPDATE mail_accounts SET config_cipher=%s,revision=revision+1,checked_at=NULL,connection_error=false
                WHERE id=%s RETURNING *""",
                (encrypt(bound), account_id),
            ).fetchone()
            db.execute(
                """UPDATE mail_drafts SET state='pending',approved_revision=NULL,scheduled_at=NULL,revision=revision+1,
                detail='Anbieterzugang erneuert. Nachricht erneut prüfen.' WHERE account_id=%s AND state IN ('queued','scheduled')""",
                (account_id,),
            )
        else:
            changed = db.execute(
                """INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target,auth_provider,oauth_subject)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (
                    account_id,
                    user["id"],
                    owner,
                    body.title.strip(),
                    cfg["address"],
                    encrypt(bound),
                    targets["imap_target"],
                    targets["smtp_target"],
                    row["provider"],
                    cfg["subject"],
                ),
            ).fetchone()
        token_cfg = {
            **cfg,
            "account_id": str(account_id),
            "user_id": str(user["id"]),
            "provider": row["provider"],
        }
        db.execute(
            """INSERT INTO inbox_oauth_tokens(account_id,user_id,config_cipher) VALUES(%s,%s,%s)
            ON CONFLICT(account_id) DO UPDATE SET config_cipher=excluded.config_cipher""",
            (account_id, user["id"], encrypt(token_cfg)),
        )
        db.execute(
            "UPDATE inbox_oauth_flows SET state='complete',config_cipher='',account_id=%s WHERE id=%s",
            (account_id, identity),
        )
        return public(changed)


@router.post("/flows/{identity}/cancel")
def cancel(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = own_flow(db, identity, user)
        if row["state"] != "complete":
            db.execute(
                "UPDATE inbox_oauth_flows SET state='cancelled',config_cipher='' WHERE id=%s", (identity,)
            )
    return {"ok": True}


def access_token(account, user, provider, target):
    with connection(user) as db:
        row = db.execute(
            """SELECT t.* FROM inbox_oauth_tokens t JOIN mail_accounts a ON a.id=t.account_id
            WHERE t.account_id=%s AND t.user_id=%s AND a.auth_provider=%s AND NOT a.revoked FOR UPDATE OF t""",
            (account, user, provider),
        ).fetchone()
        if not row:
            raise HTTPException(403, "Anbieterzugang nicht mehr freigegeben.")
        cfg = decrypt(row["config_cipher"])
        expected = destination(provider, target["protocol"], cfg["subject"])
        if (target["host"], target["port"], target["tls"]) != expected or target.get("revoked", False):
            raise HTTPException(403, "Anbieterzugang darf nur zum zugehörigen Mailserver.")
        if (cfg.get("account_id"), cfg.get("user_id"), cfg.get("provider")) != (
            str(account),
            str(user),
            provider,
        ):
            raise HTTPException(409, "Ungültige Zuordnung des Anbieterzugangs.")
        if cfg["client_id"] != registration(provider)[0]:
            raise HTTPException(409, "Anbieter-Registrierung geändert. Konto erneut verbinden.")
        if cfg["expires_at"] < time.time() + 90:
            try:
                value = token_request(
                    provider,
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": cfg["refresh_token"],
                        "scope": PROVIDERS[provider]["scope"],
                    },
                )
                cfg.update(token_values(value, cfg))
            except IncompleteMailConsent:
                raise HTTPException(
                    409, "Postfachzugriff fehlt. Konto erneut verbinden und beim Anbieter den E-Mail-Zugriff erlauben."
                ) from None
            except Exception:
                raise HTTPException(
                    409, "Anbieterzugang abgelaufen oder widerrufen. Konto erneut verbinden."
                ) from None
            db.execute(
                "UPDATE inbox_oauth_tokens SET config_cipher=%s WHERE account_id=%s", (encrypt(cfg), account)
            )
        return cfg["access_token"]
