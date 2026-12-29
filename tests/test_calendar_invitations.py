from test_rust_api import rust_server as rust_server
from datetime import date, timedelta
from uuid import uuid4
from icalendar import Calendar
from test_auth import account
from test_inbox import setup
from test_inbox_tasks import inbox_target as inbox_target
from test_calendar_sharing import event_body


def calendar(client):
    value = client.post(
        "/api/calendar/local", json=dict(id=str(uuid4()), title="Synthetic invitations")
    ).json()
    return "/api/calendar/local/" + value["id"]


def test_invitation_prepares_private_reviewable_draft_and_preserves_uid(inbox_target, monkeypatch, tmp_path, rust_server):
    client, user, cfg = setup(monkeypatch, tmp_path)
    path = calendar(client)
    event = event_body(attendees=["lea@example.test"])
    saved = client.post(path + "/events", json=event).json()
    request = dict(id=str(uuid4()), account_id=cfg["id"], revision=saved["revision"], method="REQUEST")
    response = client.post(path + "/events/" + event["id"] + "/invitation", json=request)
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft["state"] == "pending" and draft["recipients"] == ["lea@example.test"]
    assert len(draft["attachments"]) == 1
    url = "/api/inbox/drafts/" + draft["id"] + "/attachments/" + draft["attachments"][0]["id"]
    original = client.get(url).content
    ics = Calendar.from_ical(original)
    uid = str(ics.walk("VEVENT")[0]["UID"])
    assert str(ics["METHOD"]) == "REQUEST"
    assert (
        client.post(path + "/events/" + event["id"] + "/invitation", json=request).json()["revision"]
        == draft["revision"]
    )
    stranger, _ = account()
    assert stranger.get(url).status_code == 404
    changed = client.put(
        path + "/events/" + event["id"], json={**event, "revision": 1, "title": "Changed meeting"}
    )
    assert changed.status_code == 200, changed.text
    assert (
        client.post(
            "/api/inbox/drafts/" + draft["id"] + "/approve", json={"revision": draft["revision"]}
        ).status_code
        == 409
    )
    update = client.post(
        path + "/events/" + event["id"] + "/invitation", json={**request, "id": str(uuid4()), "revision": 2}
    ).json()
    updated = Calendar.from_ical(
        client.get(
            "/api/inbox/drafts/" + update["id"] + "/attachments/" + update["attachments"][0]["id"]
        ).content
    )
    assert str(updated.walk("VEVENT")[0]["UID"]) == uid
    assert int(updated.walk("VEVENT")[0]["SEQUENCE"]) > int(ics.walk("VEVENT")[0]["SEQUENCE"])
    queued=client.post('/api/inbox/drafts/'+update['id']+'/approve',json={'revision':update['revision']})
    assert queued.status_code==200,queued.text
    assert client.put(path+'/events/'+event['id'],json={**event,'revision':2,'title':'Changed after confirmation'}).status_code==200
    from database import connection
    import native_worker
    with connection(user['id']) as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 minute' WHERE id=%s",(update['id'],))
    native_worker.step('inbox')
    with connection(user['id']) as db:
        held=db.execute('SELECT state,detail FROM mail_drafts WHERE id=%s',(update['id'],)).fetchone()
    assert held['state']=='pending' and 'Einladung' in held['detail']


def test_import_preview_reply_and_update_require_explicit_revision(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    path = calendar(client)
    raw = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:original@example.test\r\nSEQUENCE:3\r\nDTSTAMP:20261030T080000Z\r\nDTSTART:20261102T100000Z\r\nDTEND:20261102T110000Z\r\nSUMMARY:Original invitation\r\nORGANIZER:mailto:lea@example.test\r\nATTENDEE:mailto:"
        + cfg["address"]
        + "\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    preview = client.post("/api/calendar/invitations/preview", json={"ics": raw})
    assert preview.status_code == 200, preview.text
    assert preview.json()["uid"] == "original@example.test"
    assert client.get(path + "/events?start=2026-11-01&end=2026-11-04").json()["items"] == []
    identity = str(uuid4())
    imported = client.post(path + "/invitations", json=dict(id=identity, ics=raw, revision=0))
    assert imported.status_code == 200, imported.text
    assert (
        client.post(path + "/invitations", json=dict(id=identity, ics=raw, revision=0)).json()["revision"]
        == 1
    )
    reply = client.post(
        path + "/events/" + identity + "/invitation",
        json=dict(id=str(uuid4()), account_id=cfg["id"], revision=1, method="REPLY", status="ACCEPTED"),
    )
    assert reply.status_code == 200, reply.text
    value = reply.json()
    document = Calendar.from_ical(
        client.get(
            "/api/inbox/drafts/" + value["id"] + "/attachments/" + value["attachments"][0]["id"]
        ).content
    )
    part = document.walk("VEVENT")[0]
    assert (
        str(part["UID"]) == "original@example.test" and str(part["ATTENDEE"].params["PARTSTAT"]) == "ACCEPTED"
    )
    assert value["recipients"] == ["lea@example.test"] and value["state"] == "pending"
    newer = raw.replace("SEQUENCE:3", "SEQUENCE:4").replace("Original invitation", "Updated invitation")
    assert (
        client.post(path + "/invitations", json=dict(id=identity, ics=newer, revision=0)).status_code == 409
    )
    assert (
        client.post(path + "/invitations", json=dict(id=identity, ics=newer, revision=1)).json()["title"]
        == "Updated invitation"
    )
    assert client.post(path + "/invitations", json=dict(id=identity, ics=raw, revision=2)).status_code == 409
    assert (
        client.post(
            "/api/calendar/invitations/preview",
            json={"ics": raw.replace("END:VEVENT", "RRULE:FREQ=SECONDLY\r\nEND:VEVENT")},
        ).status_code
        == 422
    )


def test_reply_import_is_explicit_scoped_and_idempotent(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    path = calendar(client)
    event = event_body(attendees=["lea@example.test"], repeat="weekly", timezone="Europe/Zurich")
    assert client.post(path + "/events", json=event).status_code == 200
    prepared = client.post(
        path + "/events/" + event["id"] + "/invitation",
        json=dict(id=str(uuid4()), account_id=cfg["id"], revision=1),
    ).json()
    raw = client.get(
        "/api/inbox/drafts/" + prepared["id"] + "/attachments/" + prepared["attachments"][0]["id"]
    ).content
    document = Calendar.from_ical(raw)
    assert (
        document.walk("VTIMEZONE") and document.walk("VEVENT")[0]["DTSTART"].params["TZID"] == "Europe/Zurich"
    )
    document["METHOD"] = "REPLY"
    document.walk("VEVENT")[0]["ATTENDEE"].params["PARTSTAT"] = "ACCEPTED"
    reply = document.to_ical().decode()
    preview = client.post("/api/calendar/invitations/preview", json={"ics": reply})
    assert preview.status_code == 422  # An entire series rule is not an attendee reply.
    del document.walk("VEVENT")[0]["RRULE"]
    reply = document.to_ical().decode()
    request = dict(id=event["id"], revision=1, ics=reply)
    received = client.post(path + "/invitations", json=request)
    assert received.status_code == 200, received.text
    assert received.json()["responses"] == [dict(email="lea@example.test", status="ACCEPTED")]
    assert client.post(path + "/invitations", json=request).json()["revision"] == 2
    stranger, _ = account()
    assert stranger.post(path + "/invitations", json=request).status_code == 404


# Files built the way Exchange/Outlook and Google Calendar write them, with invented people.
BERLIN = ('BEGIN:VTIMEZONE\r\nTZID:W. Europe Standard Time\r\n'
    'BEGIN:STANDARD\r\nDTSTART:16010101T030000\r\nTZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nRRULE:FREQ=YEARLY;INTERVAL=1;BYDAY=-1SU;BYMONTH=10\r\nEND:STANDARD\r\n'
    'BEGIN:DAYLIGHT\r\nDTSTART:16010101T020000\r\nTZOFFSETFROM:+0100\r\nTZOFFSETTO:+0200\r\nRRULE:FREQ=YEARLY;INTERVAL=1;BYDAY=-1SU;BYMONTH=3\r\nEND:DAYLIGHT\r\n'
    'END:VTIMEZONE\r\n')
EASTERN = ('BEGIN:VTIMEZONE\r\nTZID:Eastern Standard Time\r\n'
    'BEGIN:STANDARD\r\nDTSTART:16010101T020000\r\nTZOFFSETFROM:-0400\r\nTZOFFSETTO:-0500\r\nRRULE:FREQ=YEARLY;INTERVAL=1;BYDAY=1SU;BYMONTH=11\r\nEND:STANDARD\r\n'
    'BEGIN:DAYLIGHT\r\nDTSTART:16010101T020000\r\nTZOFFSETFROM:-0500\r\nTZOFFSETTO:-0400\r\nRRULE:FREQ=YEARLY;INTERVAL=1;BYDAY=2SU;BYMONTH=3\r\nEND:DAYLIGHT\r\n'
    'END:VTIMEZONE\r\n')
# A zone without summer time: Exchange writes the same rule as STANDARD and as DAYLIGHT.
def unchanging(name, offset):
    rules = ''.join(f'BEGIN:{kind}\r\nDTSTART:16010101T000000\r\nTZOFFSETFROM:{offset}\r\nTZOFFSETTO:{offset}\r\nEND:{kind}\r\n' for kind in ('STANDARD', 'DAYLIGHT'))
    return f'BEGIN:VTIMEZONE\r\nTZID:{name}\r\n{rules}END:VTIMEZONE\r\n'
ZURICH = ('BEGIN:VTIMEZONE\r\nTZID:Europe/Zurich\r\nX-LIC-LOCATION:Europe/Zurich\r\n'
    'BEGIN:DAYLIGHT\r\nTZOFFSETFROM:+0100\r\nTZOFFSETTO:+0200\r\nTZNAME:CEST\r\nDTSTART:19700329T020000\r\nRRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU\r\nEND:DAYLIGHT\r\n'
    'BEGIN:STANDARD\r\nTZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nTZNAME:CET\r\nDTSTART:19701025T030000\r\nRRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r\nEND:STANDARD\r\n'
    'END:VTIMEZONE\r\n')


def outlook(address, more='', zone=BERLIN, tzid='W. Europe Standard Time', start='20261110T190000', end='20261110T200000',
            method='REQUEST', stamp='20261101T080000Z', sequence=0):
    return (f'BEGIN:VCALENDAR\r\nMETHOD:{method}\r\nPRODID:Microsoft Exchange Server 2010\r\nVERSION:2.0\r\n{zone}BEGIN:VEVENT\r\n'
        'ORGANIZER;CN="Muster, Erika":mailto:erika@example.invalid\r\n'
        f'ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE;CN=Max:mail\r\n to:{address}\r\n'
        'UID:040000008200E00074C5B7101A82E008\r\nSUMMARY;LANGUAGE=de-DE:Elternabend\\, Klasse 3\r\n'
        f'DTSTART;TZID={tzid}:{start}\r\nDTEND;TZID={tzid}:{end}\r\n{more}'
        f'CLASS:PUBLIC\r\nPRIORITY:5\r\nDTSTAMP:{stamp}\r\nTRANSP:OPAQUE\r\nSTATUS:CONFIRMED\r\nSEQUENCE:{sequence}\r\n'
        'LOCATION;LANGUAGE=de-DE:Aula\r\nX-MICROSOFT-CDO-BUSYSTATUS:TENTATIVE\r\n'
        'BEGIN:VALARM\r\nDESCRIPTION:REMINDER\r\nTRIGGER;RELATED=START:-PT15M\r\nACTION:DISPLAY\r\nEND:VALARM\r\n'
        'END:VEVENT\r\nEND:VCALENDAR\r\n')


def google(address, more='', start='20261110T190000', end='20261110T200000'):
    return ('BEGIN:VCALENDAR\r\nPRODID:-//Google Inc//Google Calendar 70.9054//EN\r\nVERSION:2.0\r\nCALSCALE:GREGORIAN\r\nMETHOD:REQUEST\r\n'
        f'{ZURICH}BEGIN:VEVENT\r\nDTSTART;TZID=Europe/Zurich:{start}\r\nDTEND;TZID=Europe/Zurich:{end}\r\n{more}'
        'DTSTAMP:20261101T080000Z\r\nORGANIZER;CN=erika@example.invalid:mailto:erika@example.invalid\r\nUID:parents@google.invalid\r\n'
        f'ATTENDEE;CUTYPE=INDIVIDUAL;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=\r\n TRUE;CN={address};X-NUM-GUESTS=0:mailto:{address}\r\n'
        'X-GOOGLE-CONFERENCE:https://meet.example.invalid/abc\r\nSEQUENCE:0\r\nSTATUS:CONFIRMED\r\n'
        'SUMMARY:Elternabend\\, Klasse 3\r\nTRANSP:OPAQUE\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n')


def zone(client, name):
    path = '/api/notifications/delivery'
    client.put(path, json={**client.get(path).json(), 'timezone': name}).raise_for_status()


def understood(client, ics):
    response = client.post('/api/calendar/invitations/preview', json={'ics': ics})
    assert response.status_code == 200, response.text
    return response.json()['event']


def test_the_files_outlook_and_google_write_are_understood(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    me = cfg['address']
    zone(client, 'Europe/Zurich')
    # Outlook names the zone itself and sends its rules.
    event = understood(client, outlook(me))
    assert [event[key] for key in ('title', 'location', 'timezone', 'start', 'end', 'attendees')] == [
        'Elternabend, Klasse 3', 'Aula', 'Europe/Zurich', '2026-11-10T19:00:00+01:00', '2026-11-10T20:00:00+01:00', [me]]
    event = understood(client, outlook(me, 'RRULE:FREQ=WEEKLY;UNTIL=20261222T180000Z;INTERVAL=1;BYDAY=TU;WKST=MO\r\n'))
    assert (event['repeat'], event['timezone'], event['recurrence']['until'], event['recurrence']['weekdays']) == ('weekly', 'Europe/Zurich', '2026-12-22', [1])
    event = understood(client, google(me))
    assert (event['title'], event['timezone'], event['start']) == ('Elternabend, Klasse 3', 'Europe/Zurich', '2026-11-10T19:00:00+01:00')
    # A whole day, without a clock.
    day = google(me).replace('DTSTART;TZID=Europe/Zurich:20261110T190000', 'DTSTART;VALUE=DATE:20261110')
    event = understood(client, day.replace('DTEND;TZID=Europe/Zurich:20261110T200000', 'DTEND;VALUE=DATE:20261111'))
    assert (event['start'], event['end']) == ('2026-11-10', '2026-11-11')
    # UNTIL is the last moment an appointment may begin: the last day whose beginning lies before it.
    for rule, start, until in [
        ('FREQ=WEEKLY;WKST=MO;UNTIL=20261222T225959Z;BYDAY=TU', '20261110T190000', '2026-12-22'),
        ('FREQ=WEEKLY;UNTIL=20261222T180000Z;BYDAY=TU', '20261110T190000', '2026-12-22'),
        ('FREQ=WEEKLY;UNTIL=20261222T175959Z;BYDAY=TU', '20261110T190000', '2026-12-21'),
        # Begun in summer time, ended in winter time.
        ('FREQ=WEEKLY;UNTIL=20261110T180000Z;BYDAY=TU', '20261013T190000', '2026-11-10'),
    ]:
        event = understood(client, google(me, f'RRULE:{rule}\r\n', start, start.replace('T19', 'T20')))
        assert event['recurrence']['until'] == until, rule
    for rule, repeat, interval in [('FREQ=WEEKLY;WKST=SU;INTERVAL=2;BYDAY=TU', 'weekly', 2), ('FREQ=WEEKLY;WKST=SU;BYDAY=TU,SU', 'weekly', 1),
                                   ('FREQ=MONTHLY;BYMONTHDAY=10', 'monthly', 1)]:
        event = understood(client, google(me, f'RRULE:{rule}\r\n'))
        assert (event['repeat'], event['recurrence']['interval']) == (repeat, interval), rule
    # Outlook also names a zone by its list entry, with commas in it.
    event = understood(client, outlook(me, zone=BERLIN.replace('TZID:W. Europe Standard Time', 'TZID:(UTC+01:00) Amsterdam\\, Berlin'),
                                       tzid='"(UTC+01:00) Amsterdam, Berlin"'))
    assert (event['timezone'], event['start']) == ('Europe/Zurich', '2026-11-10T19:00:00+01:00')
    # A single appointment in another zone lands at the same moment in hers.
    event = understood(client, outlook(me, zone=EASTERN, tzid='Eastern Standard Time'))
    assert (event['timezone'], event['start']) == ('Europe/Zurich', '2026-11-11T01:00:00+01:00')
    # More than the 100 names Lumen keeps: cut, her own address first.
    crowd = ''.join(f'ATTENDEE:mailto:guest{number}@example.invalid\r\n' for number in range(150))
    event = understood(client, google(me).replace('BEGIN:VEVENT\r\n', 'BEGIN:VEVENT\r\n' + crowd))
    assert len(event['attendees']) == 100 and event['attendees'][0] == me and event['attendees'][1] == 'guest0@example.invalid'
    for hers, name, offset, start in [('Asia/Kolkata', 'India Standard Time', '+0530', '2026-11-10T19:00:00+05:30'),
                                       ('UTC', 'Greenwich Standard Time', '+0000', '2026-11-10T19:00:00Z')]:
        zone(client, hers)
        event = understood(client, outlook(me, 'RRULE:FREQ=WEEKLY;BYDAY=TU;COUNT=4\r\n', zone=unchanging(name, offset), tzid=name))
        assert (event['timezone'], event['start']) == (hers, start)


def test_a_file_that_is_refused_says_why(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    me = cfg['address']
    zone(client, 'Europe/Zurich')
    weekly = 'RRULE:FREQ=WEEKLY;BYDAY=TU\r\n'
    once = 'RECURRENCE-ID;TZID=W. Europe Standard Time:20261117T190000\r\n'
    second = 'BEGIN:VEVENT\r\nUID:040000008200E00074C5B7101A82E008\r\n' + once + 'DTSTART:20261117T190000Z\r\nDTEND:20261117T200000Z\r\nEND:VEVENT\r\n'
    for ics, word in [
        (outlook(me, weekly + 'EXDATE:20261117T180000Z\r\nEXDATE:20261124T180000Z\r\n'), 'ausgelassene'),
        (outlook(me, once), 'einzelnes Mal'),
        # A cancellation of one time must never take the whole series away.
        (outlook(me, once, method='CANCEL'), 'einzelnes Mal'),
        (outlook(me, weekly).replace('END:VCALENDAR', second + 'END:VCALENDAR'), 'mehrere Termine'),
        # A cancellation goes by the series it names; not by single times alone, nor beside somebody else's.
        (outlook(me, once, method='CANCEL').replace('END:VCALENDAR', second + 'END:VCALENDAR'), 'mehrere Termine'),
        (outlook(me, weekly, method='CANCEL').replace('END:VCALENDAR', second.replace('040000', '050000') + 'END:VCALENDAR'), 'mehrere Termine'),
        (outlook(me, zone=''), 'Zeitzone'),
        (outlook(me, 'RRULE:FREQ=MONTHLY;BYDAY=TU;BYSETPOS=2\r\n'), 'Wiederholung'),
        (google(me, 'RRULE:FREQ=MONTHLY;BYMONTHDAY=11\r\n'), 'Wiederholung'),
        (google(me, 'RRULE:FREQ=YEARLY;BYMONTHDAY=10\r\n'), 'Wiederholung'),
        (google(me, 'RRULE:FREQ=WEEKLY;WKST=SU;INTERVAL=2;BYDAY=TU,SU\r\n'), 'Wiederholung'),
        # Begun on a Tuesday: weeks counted from Monday would land on other Sundays.
        (google(me, 'RRULE:FREQ=WEEKLY;WKST=SU;INTERVAL=2;BYDAY=SU\r\n'), 'Wiederholung'),
        (outlook(me, weekly, zone=EASTERN, tzid='Eastern Standard Time'), 'Uhr'),
    ]:
        response = client.post('/api/calendar/invitations/preview', json={'ics': ics})
        assert response.status_code == 422 and word in response.json()['detail'], (word, response.text)


def test_a_newer_file_updates_and_a_cancellation_always_goes(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    me = cfg['address']
    zone(client, 'Europe/Zurich')
    path = calendar(client)
    identity = str(uuid4())
    weekly = 'RRULE:FREQ=WEEKLY;INTERVAL=1;BYDAY=TU;COUNT=4;WKST=MO\r\n'
    later = dict(more=weekly, start='20261110T193000', end='20261110T203000')

    def take(ics, revision, identity=identity):
        return client.post(path + '/invitations', json=dict(id=identity, ics=ics, revision=revision))

    def refused(response, word):
        assert response.status_code == 409 and word in response.json()['detail'], (word, response.text)

    def listed():
        return client.get(path + '/events?start=2026-11-01&end=2026-12-10').json()['items']

    refused(take(outlook(me, weekly, method='CANCEL'), 0), 'stammt kein Termin')
    # Entered by hand (or by Lumen) it carries no UID: the sentence must not say that it is not there.
    other = calendar(client)
    client.post(other + '/events', json=event_body()).raise_for_status()
    refused(client.post(other + '/invitations', json=dict(id=str(uuid4()), ics=outlook(me, weekly, method='CANCEL'), revision=0)), 'dort selbst löschen')
    imported = take(outlook(me, weekly), 0)
    assert imported.status_code == 200, imported.text
    refused(take(outlook(me, **later, stamp='20261101T090000Z'), 0, str(uuid4())), 'steht schon')
    # Her own reminder on it.
    mine = {key: imported.json()[key] for key in ('id', 'revision', 'title', 'start', 'end', 'description', 'location', 'source_id', 'repeat', 'recurrence', 'timezone', 'attendees')}
    assert client.put(path + '/events/' + identity, json={**mine, 'reminder_minutes': 30}).status_code == 200
    # The same SEQUENCE written later is the newer file; her reminder stays.
    moved = outlook(me, **later, stamp='20261101T090000Z')
    changed = take(moved, 2)
    assert changed.status_code == 200, changed.text
    assert (changed.json()['start'], changed.json()['reminder_minutes']) == ('2026-11-10T19:30:00+01:00', 30)
    assert take(moved, 0).json()['revision'] == 3
    refused(take(outlook(me, weekly, stamp='20261101T083000Z'), 3), 'nicht neuer')
    # One time she struck herself: an update would write over it, a cancellation of the series still goes.
    struck = client.patch(path + '/events/' + identity + '/occurrence', json=dict(
        operation_id=str(uuid4()), revision=3, occurrence='2026-11-17T18:30:00+00:00', scope='one', action='cancel', event=None))
    assert struck.status_code == 200, struck.text
    assert len(listed()) == 3
    refused(take(outlook(me, **later, stamp='20261101T100000Z'), 4), 'Einzelne Male')
    cancelled = take(outlook(me, weekly + 'EXDATE:20261124T180000Z\r\n', method='CANCEL', stamp='20261101T110000Z', sequence=1), 4)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()['trashed'] is True and cancelled.json()['reminder_minutes'] == 30 and listed() == []
    refused(take(moved, 0, str(uuid4())), 'wiederherstellen')
    # The same cancellation where the appointment is already gone: nothing to restore first.
    refused(take(outlook(me, weekly, method='CANCEL', stamp='20261101T120000Z', sequence=1), 0, str(uuid4())), 'schon im Papierkorb')


def test_a_cancellation_that_names_moved_times_takes_the_series(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    path, theirs = calendar(client), calendar(client)
    event = event_body(attendees=['lea@example.test'], repeat='weekly', timezone='Europe/Zurich')
    client.post(path + '/events', json=event).raise_for_status()

    def file(revision, method):
        draft = client.post(path + '/events/' + event['id'] + '/invitation',
                            json=dict(id=str(uuid4()), account_id=cfg['id'], revision=revision, method=method))
        assert draft.status_code == 200, draft.text
        return client.get('/api/inbox/drafts/' + draft.json()['id'] + '/attachments/' + draft.json()['attachments'][0]['id']).text

    identity = str(uuid4())
    client.post(theirs + '/invitations', json=dict(id=identity, ics=file(1, 'REQUEST'))).raise_for_status()
    # Then eight of its times are moved and the series is cancelled: the file names each of them beside it.
    for week in range(8):
        day = date(2026, 10, 29) + timedelta(weeks=week)
        moved = {**event, 'repeat': 'none', 'start': f'{day}T16:00:00+01:00', 'end': f'{day}T16:30:00+01:00'}
        client.patch(path + '/events/' + event['id'] + '/occurrence', json=dict(
            operation_id=str(uuid4()), revision=week + 1, occurrence=f'{day}T14:00:00+00:00', scope='one', action='save', event=moved)).raise_for_status()
    cancel = file(9, 'CANCEL')
    assert cancel.count('BEGIN:VEVENT') == 9
    cancelled = client.post(theirs + '/invitations', json=dict(id=identity, ics=cancel, revision=1))
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()['trashed'] is True
    assert client.get(theirs + '/events?start=2026-10-01&end=2026-12-31').json()['items'] == []


def test_somebody_else_in_a_shared_calendar_is_not_sent_to_a_button_she_does_not_have(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    member, other = account()
    path = calendar(client)
    grant = client.post(path + '/shares', json=dict(email=other['email'], role='editor', revision=1))
    assert grant.status_code == 200, grant.text
    member.post(path + '/membership', json=dict(grant_id=grant.json()['id'], action='accept')).raise_for_status()
    ics = google(cfg['address'])
    identity = str(uuid4())
    client.post(path + '/invitations', json=dict(id=identity, ics=ics)).raise_for_status()

    def detail(who, ics):
        response = who.post(path + '/invitations', json=dict(id=str(uuid4()), ics=ics))
        assert response.status_code == 409, response.text
        return response.json()['detail']

    assert 'den Termin öffnen' in detail(client, ics)
    for file in (ics, ics.replace('METHOD:REQUEST', 'METHOD:CANCEL')):
        assert 'nur, wer ihn eingetragen hat' in detail(member, file)
    # In the bin: she restores it first. Somebody else still could not import the file afterwards.
    client.delete(path + '/events/' + identity, params=dict(revision=1)).raise_for_status()
    assert 'wiederherstellen' in detail(client, ics)
    answer = detail(member, ics)
    assert 'Papierkorb' in answer and 'nur, wer ihn eingetragen hat' in answer and 'wiederherstellen' not in answer, answer


def test_a_series_changed_from_its_first_time_on_takes_its_invitation_along(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    member, other = account()
    me = cfg['address']
    zone(client, 'Europe/Zurich')
    zone(member, 'Europe/Zurich')
    weekly = 'RRULE:FREQ=WEEKLY;BYDAY=TU;COUNT=4\r\n'
    newer = outlook(me, weekly, start='20261110T193000', end='20261110T203000', stamp='20261101T090000Z')

    def split(action, who=client):
        path, series, rest, operation = calendar(client), str(uuid4()), str(uuid4()), str(uuid4())
        response = client.post(path + '/invitations', json=dict(id=series, ics=outlook(me, weekly)))
        assert response.status_code == 200, response.text
        if who is not client:
            grant = client.post(path + '/shares', json=dict(email=other['email'], role='editor', revision=1)).json()
            who.post(path + '/membership', json=dict(grant_id=grant['id'], action='accept')).raise_for_status()
        event = {key: response.json()[key] for key in ('title', 'start', 'end', 'description', 'location', 'repeat', 'recurrence', 'timezone', 'attendees')}
        who.patch(f'{path}/events/{series}/occurrence', json=dict(
            operation_id=operation, revision=1, occurrence='2026-11-10T18:00:00+00:00', scope='following', action=action,
            event={**event, 'id': rest, 'title': 'Mine'} if action == 'save' else None)).raise_for_status()
        return path, series, rest, operation

    def take(path, ics, identity, revision=0, who=client):
        return who.post(path + '/invitations', json=dict(id=identity, ics=ics, revision=revision))

    def titles(path):
        return [item['title'] for item in client.get(path + '/events?start=2026-11-01&end=2026-12-10').json()['items']]

    # Deleted from the first time on: a later cancellation knows where the appointment went.
    path, *_ = split('cancel')
    response = take(path, outlook(me, weekly, method='CANCEL', stamp='20261101T100000Z', sequence=1), str(uuid4()))
    assert response.status_code == 409 and 'schon im Papierkorb' in response.json()['detail'], response.text
    # Changed from the first time on: a newer file goes into the series that goes on, and nowhere else.
    path, series, rest, _ = split('save')
    assert titles(path) == ['Mine'] * 4
    assert 'den Termin öffnen' in take(path, newer, str(uuid4())).json()['detail']
    response = take(path, newer, rest, 1)
    assert response.status_code == 200, response.text
    assert titles(path) == ['Elternabend, Klasse 3'] * 4
    # Taken back, the invitation is where it was.
    path, series, rest, operation = split('save')
    client.post(f'{path}/events/{series}/undo', json=dict(operation_id=operation, revision=2)).raise_for_status()
    response = take(path, newer, series, 3)
    assert response.status_code == 200, response.text
    assert titles(path) == ['Elternabend, Klasse 3'] * 4
    # Somebody else who changes it does not get her invitation: it stays with her, and nothing is added twice.
    path, series, rest, _ = split('save', member)
    assert take(path, newer, rest, 1, member).status_code == 409
    # The row it stays with is closed and opens for nobody, so the sentence sends no one there.
    for who in (client, member):
        response = take(path, newer, str(uuid4()), who=who)
        assert response.status_code == 409 and 'Einzelne Male' in response.json()['detail'], response.text
    assert titles(path) == ['Mine'] * 4


def test_a_newer_file_does_not_run_a_shortened_series_again(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    me = cfg['address']
    zone(client, 'Europe/Zurich')
    weekly = 'RRULE:FREQ=WEEKLY;BYDAY=TU;COUNT=4\r\n'
    keys = ('title', 'start', 'end', 'description', 'location', 'repeat', 'recurrence', 'timezone', 'attendees')

    def series():
        path, identity = calendar(client), str(uuid4())
        response = client.post(path + '/invitations', json=dict(id=identity, ics=outlook(me, weekly)))
        assert response.status_code == 200, response.text
        return path, identity, {key: response.json()[key] for key in keys}

    # "This and following" from the given week in November on, as the app asks it.
    def split(path, identity, event, day, count, revision=1, action='save'):
        rest, operation = str(uuid4()), str(uuid4())
        later = {**event, 'id': rest, 'title': 'Mine', 'start': f'2026-11-{day}T19:00:00+01:00', 'end': f'2026-11-{day}T20:00:00+01:00',
                 'recurrence': {**event['recurrence'], 'count': count}}
        response = client.patch(f'{path}/events/{identity}/occurrence', json=dict(operation_id=operation, revision=revision,
            occurrence=f'2026-11-{day}T18:00:00+00:00', scope='following', action=action, event=later if action == 'save' else None))
        assert response.status_code == 200, response.text
        return rest, operation

    def take(path, identity, revision, sequence=0):
        ics = outlook(me, weekly, stamp='20261101T090000Z', sequence=sequence).replace(':Aula', ':Turnhalle')
        return client.post(path + '/invitations', json=dict(id=identity, ics=ics, revision=revision))

    def shown(path):
        # The answer goes by row, whose ids are drawn at random; the page puts them in order of time.
        items = client.get(path + '/events?start=2026-11-01&end=2026-12-10').json()['items']
        return [(item['title'], item['location']) for item in sorted(items, key=lambda item: item['start'])]

    def refused(response):
        assert response.status_code == 409 and 'Einzelne Male' in response.json()['detail'], response.text

    # From the third time on changed: the file must not run the shortened part four times again, beside the later one.
    path, identity, event = series()
    split(path, identity, event, 24, 2)
    for sequence in (0, 1):
        refused(take(path, identity, 2, sequence))
    assert shown(path) == [('Elternabend, Klasse 3', 'Aula')] * 2 + [('Mine', 'Aula')] * 2
    # From the third time on deleted: nor bring those back.
    path, identity, event = series()
    split(path, identity, event, 24, 2, action='cancel')
    refused(take(path, identity, 2))
    assert shown(path) == [('Elternabend, Klasse 3', 'Aula')] * 2
    # The shortened part changed from its first time on takes the invitation into a third row: still shortened.
    path, identity, event = series()
    split(path, identity, event, 24, 2)
    rest, _ = split(path, identity, event, 10, 2, revision=2)
    refused(take(path, rest, 1))
    assert len(shown(path)) == 4
    # Taken back, it runs as the file says, and the newer file goes in.
    path, identity, event = series()
    _, operation = split(path, identity, event, 24, 2)
    client.post(f'{path}/events/{identity}/undo', json=dict(operation_id=operation, revision=2)).raise_for_status()
    response = take(path, identity, 3)
    assert response.status_code == 200, response.text
    assert shown(path) == [('Elternabend, Klasse 3', 'Turnhalle')] * 4
    # A rule she changed for the whole series, never split, is taken back by a newer file as before.
    path, identity, event = series()
    client.put(f'{path}/events/{identity}', json={**event, 'id': identity, 'revision': 1, 'source_id': None,
        'recurrence': {**event['recurrence'], 'count': 3}}).raise_for_status()
    response = take(path, identity, 2, 1)
    assert response.status_code == 200, response.text
    assert len(shown(path)) == 4


def test_what_she_sent_from_lumen_never_goes_out_again_with_a_lower_number(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    me = cfg['address']
    zone(client, 'Europe/Zurich')
    weekly = 'RRULE:FREQ=WEEKLY;BYDAY=TU;COUNT=4\r\n'
    published = outlook('lea@example.test', weekly, method='PUBLISH')
    organized = 'ORGANIZER;CN="Muster, Erika":mailto:erika@example.invalid\r\n'
    assert organized in published

    def sent(path, identity, revision):
        draft = client.post(f'{path}/events/{identity}/invitation', json=dict(id=str(uuid4()), account_id=cfg['id'], revision=revision))
        assert draft.status_code == 200, draft.text
        url = f"/api/inbox/drafts/{draft.json()['id']}/attachments/{draft.json()['attachments'][0]['id']}"
        part = Calendar.from_ical(client.get(url).text).walk('VEVENT')[0]
        return str(part['UID']), int(part['SEQUENCE'])

    def changed(ics, send):
        path, identity, rest = calendar(client), str(uuid4()), str(uuid4())
        event = client.post(path + '/invitations', json=dict(id=identity, ics=ics)).json()
        event = {key: event[key] for key in ('title', 'start', 'end', 'description', 'location', 'repeat', 'recurrence', 'timezone', 'attendees')}
        client.put(f'{path}/events/{identity}', json={**event, 'id': identity, 'revision': 1, 'source_id': None}).raise_for_status()
        before = sent(path, identity, 2) if send else None
        client.patch(f'{path}/events/{identity}/occurrence', json=dict(operation_id=str(uuid4()), revision=2, scope='following',
            action='save', occurrence='2026-11-10T18:00:00+00:00',
            event={**event, 'id': rest, 'start': '2026-11-10T19:30:00+01:00', 'end': '2026-11-10T20:30:00+01:00'})).raise_for_status()
        return path, rest, before

    # A file without an organizer, and her own file: in both she is the one who invites.
    for line in ('', f'ORGANIZER:mailto:{me}\r\n'):
        path, rest, (uid, number) = changed(published.replace(organized, line), True)
        new_uid, new_number = sent(path, rest, 1)
        assert new_uid != uid or new_number > number, (line, number, new_number)
    # Nothing sent from it yet: the invitation goes along, and a newer file finds the series that goes on.
    path, rest, _ = changed(published.replace(organized, ''), False)
    response = client.post(path + '/invitations', json=dict(id=rest, revision=1,
        ics=published.replace(organized, '').replace('20261101T080000Z', '20261101T090000Z')))
    assert response.status_code == 200, response.text


def test_of_several_blocks_the_newest_says_how_new_a_file_is(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    me = cfg['address']
    zone(client, 'Europe/Zurich')
    path = calendar(client)
    identity = str(uuid4())
    weekly = 'RRULE:FREQ=WEEKLY;BYDAY=TU;COUNT=4\r\n'
    client.post(path + '/invitations', json=dict(id=identity, ics=outlook(me, weekly))).raise_for_status()
    # A time that was moved before the series was cancelled stands first in the file, with its older stamp.
    moved = ('BEGIN:VEVENT\r\nUID:040000008200E00074C5B7101A82E008\r\nRECURRENCE-ID:20261117T180000Z\r\nDTSTAMP:20261101T070000Z\r\n'
             'DTSTART:20261118T180000Z\r\nDTEND:20261118T190000Z\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\n')
    cancel = outlook(me, weekly, method='CANCEL', stamp='20261101T090000Z').replace('BEGIN:VEVENT\r\n', moved, 1)
    response = client.post(path + '/invitations', json=dict(id=identity, ics=cancel, revision=1))
    assert response.status_code == 200, response.text
    assert response.json()['trashed'] is True
