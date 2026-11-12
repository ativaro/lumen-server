"""Stored Inbox provider tokens for the Python mail transport. The OAuth flow itself is native."""

import json
import os
import time
from uuid import UUID

import httpx
from fastapi import HTTPException

from .db import connection
from .service_access import service_cipher

CALENDAR_SCOPES={
    'google':'openid email https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.calendarlist.readonly',
    'microsoft':'openid email profile offline_access https://graph.microsoft.com/Calendars.ReadWrite',
}


def requested_scope(provider,purpose='mail'):
    return CALENDAR_SCOPES[provider] if purpose=='calendar' else PROVIDERS[provider]['scope']
PROVIDERS = {
    "google": {
        "token": "https://oauth2.googleapis.com/token",
        "scope": "openid email https://mail.google.com/",
        "imap": ("imap.gmail.com", 993, "ssl"),
        "smtp": ("smtp.gmail.com", 465, "ssl"),
    },
    "microsoft": {
        "token": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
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


def token_request(provider, body, *, purpose='mail'):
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
        required = set(requested_scope(provider,purpose).split()) - {"openid", "email", "profile", "offline_access"}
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
