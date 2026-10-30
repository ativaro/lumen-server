"""Bounded CalDAV discovery/read and conditional event writes; no local recurrence engine."""

import base64
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit, unquote, quote
from uuid import uuid4
from defusedxml.ElementTree import fromstring
from icalendar import Calendar, Event
from fastapi import HTTPException
from .service_access import https_request

D = "{DAV:}"
C = "{urn:ietf:params:xml:ns:caldav}"
LIMIT = 4 * 1024**2


def origin(target):
    host = target["host"]
    return "https://" + ("[" + host + "]" if ":" in host else host) + ":" + str(target["port"])


def safe_path(value, target):
    base = urlsplit(origin(target))
    parsed = urlsplit(urljoin(origin(target) + "/", value))
    decoded = unquote(parsed.path)
    if (
        not value
        or len(value) > 2000
        or parsed.scheme != "https"
        or parsed.hostname != base.hostname
        or (parsed.port or 443) != base.port
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or not parsed.path.startswith("/")
        or "\\" in decoded
        or any(ord(c) < 32 or ord(c) == 127 for c in decoded)
        or any(part in (".", "..") for part in decoded.split("/"))
    ):
        raise ValueError("Invalid calendar resource")
    return quote(parsed.path, safe="/%:@-._~!$&'()*+,;=")


def request(target, cfg, method, path, body=None, headers=None):
    path = safe_path(path, target)
    auth = base64.b64encode((cfg["username"] + ":" + cfg["password"]).encode()).decode()
    return https_request(
        urlsplit(origin(target)),
        method,
        path,
        body,
        {"Authorization": "Basic " + auth, "Accept": "application/xml, text/calendar", **(headers or {})},
        limit=LIMIT,
    )


def properties(target, cfg, path, names, depth="0", report=None):
    body = report or (
        '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>'
        + names
        + "</d:prop></d:propfind>"
    )
    status, _, raw = request(
        target,
        cfg,
        "REPORT" if report else "PROPFIND",
        path,
        body.encode(),
        {"Depth": depth, "Content-Type": "application/xml; charset=utf-8"},
    )
    if status != 207:
        raise ValueError("Calendar query refused")
    root = fromstring(raw, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    if root.tag != D + "multistatus":
        raise ValueError("Invalid DAV response")
    rows = []
    for response in root.findall(D + "response"):
        path = safe_path(response.findtext(D + "href", ""), target)
        for propstat in response.findall(D + "propstat"):
            status = propstat.findtext(D + "status", "").split()
            prop = propstat.find(D + "prop")
            if len(status) >= 2 and status[1] == "200" and prop is not None:
                rows.append((path, prop))
        if len(rows) > 1000:
            raise ValueError("Calendar response limit")
    return rows


def collections(target, cfg):
    names = "<d:current-user-principal/><c:calendar-home-set/><d:resourcetype/><d:displayname/><d:current-user-privilege-set/>"
    rows = properties(target, cfg, cfg["path"], names)
    direct = [
        {"path": path, "name": p.findtext(D + "displayname", "Calendar")[:200], 'writable':can_write(p)}
        for path, p in rows
        if p.find(D + "resourcetype/" + C + "calendar") is not None
    ]
    if direct:
        return direct[:100]
    home = next(
        (
            p.findtext(C + "calendar-home-set/" + D + "href")
            for _, p in rows
            if p.find(C + "calendar-home-set/" + D + "href") is not None
        ),
        None,
    )
    if not home:
        principal = next(
            (
                p.findtext(D + "current-user-principal/" + D + "href")
                for _, p in rows
                if p.find(D + "current-user-principal/" + D + "href") is not None
            ),
            None,
        )
        if not principal:
            raise ValueError("No calendar principal")
        rows = properties(target, cfg, principal, "<c:calendar-home-set/>")
        home = next(
            (
                p.findtext(C + "calendar-home-set/" + D + "href")
                for _, p in rows
                if p.find(C + "calendar-home-set/" + D + "href") is not None
            ),
            None,
        )
    if not home:
        raise ValueError("No calendar home")
    rows = properties(target, cfg, home, "<d:resourcetype/><d:displayname/><d:current-user-privilege-set/>", depth="1")
    return [
        {"path": path, "name": p.findtext(D + "displayname", "Calendar")[:200], 'writable':can_write(p)}
        for path, p in rows
        if p.find(D + "resourcetype/" + C + "calendar") is not None
    ][:100]


def selected(target, cfg, path):
    path = safe_path(path, target)
    if not any(item["path"] == path for item in collections(target, cfg)):
        raise HTTPException(404, "Dieser Kalender ist nicht mehr verfügbar.")
    return path


def can_write(properties):
    privileges=properties.find(D+'current-user-privilege-set')
    return None if privileges is None else any(privileges.find('.//'+D+name) is not None for name in ('all','write'))


def event_fields(event):
    start = event.decoded("dtstart", None)
    end = event.decoded("dtend", None)
    if not isinstance(start, date):
        raise ValueError("Event has no start")
    if end is None:
        end = start + event.decoded("duration", timedelta(days=1) if type(start) is date else timedelta())
    return dict(
        uid=str(event.get("uid", ""))[:500],
        title=str(event.get("summary", ""))[:500],
        start=start.isoformat(),
        end=end.isoformat(),
        description=str(event.get("description", ""))[:12000],
        location=str(event.get("location", ""))[:500],
        recurring=any(key in event for key in ("rrule", "rdate", "exdate", "recurrence-id")),
        invited=bool(event.get("attendee") or event.get("organizer")),
        busy=str(event.get('transp','OPAQUE')).upper()!='TRANSPARENT',
        **({'occurrence_key':event.decoded('recurrence-id').isoformat()} if 'recurrence-id' in event else {}),
    )


def events(target, cfg, calendar, start, end):
    calendar = selected(target, cfg, calendar)
    begin, finish = start.strftime("%Y%m%dT000000Z"), end.strftime("%Y%m%dT000000Z")
    report = (
        '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>'
        '<d:getetag/><c:calendar-data><c:expand start="'
        + begin
        + '" end="'
        + finish
        + '"/></c:calendar-data></d:prop><c:filter><c:comp-filter name="VCALENDAR">'
        '<c:comp-filter name="VEVENT"><c:time-range start="'
        + begin
        + '" end="'
        + finish
        + '"/></c:comp-filter></c:comp-filter></c:filter></c:calendar-query>'
    )
    result = []
    for path, prop in properties(target, cfg, calendar, "", depth="1", report=report):
        if not path.startswith(calendar.rstrip("/") + "/"):
            raise ValueError("Resource outside selected calendar")
        data = prop.findtext(C + "calendar-data")
        if not data:
            continue
        for event in Calendar.from_ical(data).walk("VEVENT"):
            if "rrule" in event or "rdate" in event:
                raise ValueError("Calendar server did not expand recurrence")
            result.append(
                {"path": path, "etag": prop.findtext(D + "getetag", "")[:500], **event_fields(event)}
            )
            if len(result) > 500:
                raise HTTPException(413, "Zu viele Termine. Bitte einen kürzeren Zeitraum wählen.")
    return sorted(result, key=lambda item: item["start"])


def prepare(target, cfg, values):
    calendar = selected(target, cfg, values["calendar"])
    path = values.get("path")
    if path:
        path = safe_path(path, target)
        if not path.startswith(calendar.rstrip("/") + "/") or not values.get("etag", "").startswith('"'):
            raise ValueError("Invalid event revision")
        status, headers, raw = request(target, cfg, "GET", path)
        if status != 200 or headers.get("etag") != values["etag"]:
            raise HTTPException(409, "Der Termin wurde inzwischen geändert. Bitte neu laden.")
        body = Calendar.from_ical(raw)
        records = body.walk("VEVENT")
        if len(records) != 1 or any(
            key in records[0]
            for key in ("rrule", "rdate", "exdate", "recurrence-id", "attendee", "organizer")
        ):
            raise HTTPException(409, "Serien und Einladungen bitte im ursprünglichen Kalender bearbeiten.")
        event = records[0]
        before = event_fields(event)
    else:
        body, event = Calendar(), Event()
        body.add("version", "2.0")
        body.add("prodid", "-//Lumen Server//Calendar//EN")
        event.add("uid", str(uuid4()) + "@lumen.invalid")
        body.add_component(event)
        path = calendar.rstrip("/") + "/" + str(uuid4()) + ".ics"
        before = None
    def same_time(original,requested):
        if isinstance(original,datetime) and isinstance(requested,datetime):
            if original.tzinfo is None:
                return original==requested.replace(tzinfo=None)
            return requested.tzinfo is not None and original.astimezone(timezone.utc)==requested.astimezone(timezone.utc)
        return type(original) is type(requested) and original==requested

    original_start=event.decoded('dtstart',None)
    original_end=event.decoded('dtend',None)
    if original_end is None and original_start is not None:
        original_end=original_start+event.decoded('duration',timedelta(days=1) if type(original_start) is date else timedelta())
    keep_times=same_time(original_start,values['start']) and same_time(original_end,values['end'])
    for key in ("dtstamp", "summary", "description", "location"):
        event.pop(key, None)
    event.add("dtstamp", datetime.now(timezone.utc))
    if not keep_times:
        for key in ('dtstart','dtend','duration'):
            event.pop(key,None)
        event.add("dtstart", values["start"])
        event.add("dtend", values["end"])
    for key, field in (("summary", "title"), ("description", "description"), ("location", "location")):
        event.add(key, values[field])
    event["sequence"] = int(event.get("sequence", 0)) + 1
    return dict(
        path=path,
        etag=values.get("etag", ""),
        ics=body.to_ical().decode(),
        before=before,
        after=event_fields(event),
    )
