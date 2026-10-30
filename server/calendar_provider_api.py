"""Bounded provider calendar APIs behind the existing read/proposal contract."""

from datetime import datetime, time, timezone
from urllib.parse import quote, urlencode, urlsplit
import json

import httpx
from fastapi import HTTPException

from .calendar_oauth import access_token

BASES = {"google": "https://www.googleapis.com/calendar/v3", "microsoft": "https://graph.microsoft.com/v1.0"}


def request(account, cfg, method, path, body=None, headers=None):
    if not path.startswith("/") or path.startswith("//") or any(c in path for c in "\r\n\0#"):
        raise ValueError("Invalid provider path")
    token = access_token(account, {"id": account["user_id"]})
    with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
        with client.stream(
            method,
            BASES[account["provider"]] + path,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json",
                "Prefer": 'outlook.timezone="UTC"',
                **(headers or {}),
            },
            json=body,
        ) as response:
            raw = bytearray()
            for chunk in response.iter_bytes():
                raw.extend(chunk)
                if len(raw) > 4 * 1024**2:
                    raise HTTPException(413, "Kalenderantwort zu groß. Zeitraum verkleinern.")
            if response.status_code in (401, 403):
                raise HTTPException(
                    409, "Kalenderzugriff beim Anbieter prüfen oder die Kalenderanmeldung erneuern."
                )
            return (
                response.status_code,
                {key.lower(): value for key, value in response.headers.items()},
                json.loads(raw) if raw else {},
            )


def pages(account, cfg, path, params, *, google_key="items"):
    original = path
    rows = []
    size = 0
    for _ in range(25):
        status, _, data = request(account, cfg, "GET", path + ("?" + urlencode(params) if params else ""))
        if status != 200 or not isinstance(data, dict):
            raise ValueError("Provider read rejected")
        size += len(json.dumps(data).encode())
        if size > 8 * 1024**2:
            raise HTTPException(413, "Kalenderzeitraum zu groß. Zeitraum verkleinern.")
        values = data.get(google_key if account["provider"] == "google" else "value", [])
        if not isinstance(values, list):
            raise ValueError("Invalid provider list")
        rows.extend(values)
        if len(rows) > 5000:
            raise HTTPException(413, "Zu viele Kalenderdaten. Zeitraum verkleinern.")
        if account["provider"] == "google":
            token = data.get("nextPageToken")
            if not token:
                return rows
            if not isinstance(token, str) or len(token) > 4000:
                raise ValueError("Invalid page token")
            params = {**params, "pageToken": token}
        else:
            link = data.get("@odata.nextLink")
            if not link:
                return rows
            parsed = urlsplit(link)
            base = urlsplit(BASES["microsoft"])
            if (
                parsed.scheme != "https"
                or parsed.hostname != base.hostname
                or parsed.port not in (None, 443)
                or parsed.username
                or parsed.password
                or parsed.fragment
                or parsed.path != base.path + original
                or len(link) > 10000
            ):
                raise ValueError("Invalid provider page destination")
            path = original + ("?" + parsed.query if parsed.query else "")
            params = {}
    raise HTTPException(413, "Zu viele Kalenderseiten. Zeitraum verkleinern.")


def collections(account, cfg):
    google = account["provider"] == "google"
    rows = pages(
        account,
        cfg,
        "/users/me/calendarList" if google else "/me/calendars",
        {"maxResults": 250} if google else {"$top": 100},
    )
    if len(rows) > 500:
        raise HTTPException(413, "Mehr als500 Kalender. Auswahl beim Anbieter verkleinern.")
    result = []
    for row in rows:
        identity = row.get("id")
        if not isinstance(identity, str) or not 0 < len(identity) <= 2000:
            raise ValueError("Invalid calendar ID")
        if row.get("deleted"):
            continue
        result.append(
            dict(
                path=identity,
                name=str(row.get("summary" if google else "name", "Kalender"))[:200],
                writable=row.get("accessRole") in ("owner", "writer")
                if google
                else row.get("canEdit") is True,
            )
        )
    return result


def selected(account, cfg, calendar):
    return next((row for row in collections(account, cfg) if row["path"] == calendar), None)


def endpoint(account, calendar):
    return (
        "/calendars/" + quote(calendar, safe="") + "/events"
        if account["provider"] == "google"
        else "/me/calendars/" + quote(calendar, safe="") + "/events"
    )


def fields(account, row):
    google = account["provider"] == "google"

    def moment(name):
        value = row[name]
        if google:
            if "date" in value:
                return value["date"]
            result = datetime.fromisoformat(value["dateTime"])
        else:
            if row.get("isAllDay"):
                return value["dateTime"][:10]
            result = datetime.fromisoformat(value["dateTime"])
            if result.tzinfo is None and value.get("timeZone") == "UTC":
                result = result.replace(tzinfo=timezone.utc)
        if result.tzinfo is None:
            raise ValueError("Provider returned a floating event time")
        return result.isoformat()

    identity = row.get("id")
    if not isinstance(identity, str) or not 0 < len(identity) <= 2000:
        raise ValueError("Invalid event ID")
    start, end = moment("start"), moment("end")
    if len(start) == 10 and len(end) != 10 or len(start) > 10 and len(end) == 10:
        raise ValueError("Invalid event interval")
    if end <= start if len(start) == 10 else datetime.fromisoformat(end) <= datetime.fromisoformat(start):
        raise ValueError("Event end must follow start")
    description = (
        str(row.get("description", ""))
        if google
        else str(row.get("body", {}).get("content", row.get("bodyPreview", "")))
    )
    if not google and row.get("body", {}).get("contentType", "").lower() == "html":
        from .mail_transport import MailText

        parser = MailText()
        parser.feed(description)
        parser.close()
        description = "".join(parser.parts).strip()
    attendees = [
        str(value.get("email", "") if google else value.get("emailAddress", {}).get("address", ""))[:320]
        for value in row.get("attendees", [])[:100]
    ]
    return dict(
        path=identity,
        etag=str(row.get("etag" if google else "@odata.etag", ""))[:500],
        uid=str(row.get("iCalUID" if google else "iCalUId", ""))[:1000],
        title=str(row.get("summary" if google else "subject", "Termin"))[:500],
        start=start,
        end=end,
        description=description[:12000],
        truncated=len(description) > 12000,
        location=str(row.get("location", "") if google else row.get("location", {}).get("displayName", ""))[
            :500
        ],
        recurring=bool(row.get("recurringEventId") or row.get("recurrence"))
        if google
        else row.get("type") not in (None, "singleInstance"),
        invited=bool(row.get("attendees")),
        attendees=attendees,
        busy=row.get("transparency") != "transparent" if google else row.get("showAs") != "free",
    )


def events(account, cfg, calendar, start, end):
    if selected(account, cfg, calendar) is None:
        raise HTTPException(404, "Kalender beim Anbieter nicht verfügbar.")
    first = (
        start.astimezone(timezone.utc)
        if isinstance(start, datetime)
        else datetime.combine(start, time(), timezone.utc)
    ).isoformat()
    last = (
        end.astimezone(timezone.utc)
        if isinstance(end, datetime)
        else datetime.combine(end, time(), timezone.utc)
    ).isoformat()
    google = account["provider"] == "google"
    path = (
        endpoint(account, calendar)
        if google
        else endpoint(account, calendar).removesuffix("/events") + "/calendarView"
    )
    params = (
        dict(timeMin=first, timeMax=last, singleEvents="true", showDeleted="false", maxResults=2500)
        if google
        else dict(startDateTime=first, endDateTime=last, **{"$top": 500})
    )
    return [
        fields(account, row)
        for row in pages(account, cfg, path, params)
        if row.get("status") != "cancelled" and not row.get("isCancelled")
    ]


def prepare(account, cfg, values):
    calendar = selected(account, cfg, values["calendar"])
    if not calendar or not calendar["writable"]:
        raise HTTPException(403, "Dieser Anbieter-Kalender erlaubt keine Terminänderungen.")
    base = endpoint(account, values["calendar"])
    before = None
    if values.get("path"):
        status, _, original = request(account, cfg, "GET", base + "/" + quote(values["path"], safe=""))
        if status != 200:
            raise HTTPException(409, "Termin nicht mehr verfügbar.")
        before = fields(account, original)
        if (
            before["etag"] != values["etag"]
            or before["recurring"]
            or before["invited"]
            or before["truncated"]
        ):
            raise HTTPException(
                409, "Termin geändert, Serie oder Einladung. Im ursprünglichen Kalender prüfen."
            )
    google = account["provider"] == "google"

    def stamp(value):
        if type(value) is datetime:
            return (
                {"dateTime": value.isoformat()}
                if google
                else {
                    "dateTime": value.astimezone(timezone.utc).replace(tzinfo=None).isoformat(),
                    "timeZone": "UTC",
                }
            )
        return (
            {"date": value.isoformat()}
            if google
            else {"dateTime": value.isoformat() + "T00:00:00", "timeZone": "UTC"}
        )

    content = {
        "summary" if google else "subject": values["title"],
        "start": stamp(values["start"]),
        "end": stamp(values["end"]),
    }
    if google:
        content.update(description=values["description"], location=values["location"])
    else:
        content.update(
            body={"contentType": "text", "content": values["description"]},
            location={"displayName": values["location"]},
            isAllDay=type(values["start"]) is not datetime,
        )
    if not before:
        content["id" if google else "transactionId"] = values["id"].hex if google else str(values["id"])
    else:
        for field, remote_field in [
            ("title", "summary" if google else "subject"),
            ("description", "description" if google else "body"),
            ("location", "location"),
            ("start", "start"),
            ("end", "end"),
        ]:
            same = (
                values[field] == before[field]
                if field not in ("start", "end")
                else values[field].isoformat() == before[field]
                if type(values[field]) is not datetime
                else datetime.fromisoformat(before[field]) == values[field]
            )
            if same:
                content.pop(remote_field, None)
        if not google and "start" not in content and "end" not in content:
            content.pop("isAllDay", None)
    after = {
        key: values[key].isoformat() if key in ("start", "end") else values[key]
        for key in ("title", "start", "end", "description", "location")
    }
    return dict(
        before=before,
        after=after,
        provider=account["provider"],
        calendar=values["calendar"],
        path=values.get("path", ""),
        etag=values.get("etag", ""),
        content=content,
        account_revision=account["revision"],
    )


def apply(account, cfg, payload):
    if payload["provider"] != account["provider"] or payload["account_revision"] != account["revision"]:
        return 412
    calendar = selected(account, cfg, payload["calendar"])
    if not calendar or not calendar["writable"]:
        return 412
    path = endpoint(account, payload["calendar"])
    if payload["path"]:
        path += "/" + quote(payload["path"], safe="")
    if account["provider"] == "google":
        path += "?sendUpdates=none"
    status, _, _ = request(
        account,
        cfg,
        "PATCH" if payload["path"] else "POST",
        path,
        payload["content"],
        {"If-Match": payload["etag"]} if payload["path"] else {},
    )
    return status
