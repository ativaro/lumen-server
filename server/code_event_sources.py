"""Selected, permission-checked event inputs for the existing v3 runner."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
from .db import connection

from fastapi import HTTPException


KINDS = ('message', 'calendar', 'note', 'service')


def guard_legacy_edit(before,after,version):
    """Old editors may retain advanced plans, never silently reset their source."""
    old=json.loads(before);new=json.loads(after)
    if old.get('version')!=3:return
    from .code_block_v3 import config
    source=config(old['nodes'][0]);trigger=source.get('trigger',{})
    extended=trigger.get('kind') in KINDS or bool({'event','recursive'} & trigger.keys())
    if extended and (new.get('version')!=3 or config(new['nodes'][0])!=source) and version!=1:
        raise HTTPException(409,'Dieser Editor unterstützt die gespeicherten Ereigniseinstellungen nicht vollständig. Die Quelle in einem aktuellen Lumen-Editor ändern; die Automation bleibt unverändert.')


def validate(trigger, source_kind):
    kind = trigger['kind']
    allowed = {
        'message': {'kind', 'account_id', 'mailbox', 'sender', 'sample'},
        'calendar': {'kind', 'account_id', 'calendar', 'calendar_id', 'timezone', 'event', 'minutes', 'sample'},
        'note': {'kind', 'event', 'project_id'},
        'service': {'kind', 'service_id', 'revision', 'event', 'sample_id'},
    }[kind]
    if set(trigger) - allowed or source_kind != {'note': 'file', 'service': 'text'}.get(kind, kind):
        raise ValueError('Auslöser und gewählte Quelle passen nicht zusammen.')
    for key in ('account_id', 'calendar_id', 'service_id', 'project_id', 'sample_id'):
        if trigger.get(key):
            if not isinstance(trigger[key], str):raise ValueError('Ungültige Ereignisquelle.')
            UUID(trigger[key])
    for key in ('mailbox', 'sender', 'calendar', 'event'):
        if key in trigger and (not isinstance(trigger[key], str) or len(trigger[key]) > 2000 or any(ord(c) < 32 for c in trigger[key])):
            raise ValueError('Ungültiger Ereignisfilter.')
    if kind == 'note' and trigger.get('event', 'changed') not in ('created', 'changed'):
        raise ValueError('Notiz erstellt oder geändert wählen.')
    if kind == 'calendar':
        if trigger.get('calendar_id') and (trigger.get('account_id') or trigger.get('calendar')):
            raise ValueError('Nur eine Kalenderquelle auswählen.')
        if 'timezone' in trigger:
            try:ZoneInfo(trigger['timezone'])
            except (TypeError,ValueError,ZoneInfoNotFoundError):raise ValueError('Ungültige Kalenderzeitzone.') from None
        if trigger.get('event', 'upcoming') not in ('created', 'changed', 'upcoming'):
            raise ValueError('Terminereignis auswählen.')
        if type(trigger.get('minutes', 30)) is not int or not 0 <= trigger.get('minutes', 30) <= 10080:
            raise ValueError('Vorlauf: null bis 10.080 Minuten.')
    if 'revision' in trigger and (type(trigger['revision']) is not int or trigger['revision'] < 0):
        raise ValueError('Ungültige Verbindungsfassung.')
    sample = trigger.get('sample')
    if sample is not None:
        keys = {'uid', 'validity'} if kind == 'message' else {'uid', 'start'}
        if not isinstance(sample, dict) or set(sample) != keys:
            raise ValueError('Ein tatsächliches Beispiel aus dieser Quelle auswählen.')
        if kind == 'message':
            if type(sample['uid']) is not int or not 1 <= sample['uid'] <= 4294967295 or not isinstance(sample['validity'], str) or not sample['validity'].isdigit():
                raise ValueError('Ungültige Nachrichtenfassung.')
        elif any(not isinstance(v, str) or len(v) > 500 for v in sample.values()):
            raise ValueError('Ungültiges Terminbeispiel.')


def checked(db, source, user):
    chosen = source.get('trigger', {})
    kind = chosen.get('kind')
    if kind == 'message':
        from .inbox import owned, target
        if not chosen.get('account_id') or not chosen.get('mailbox') or not chosen.get('sample'):
            raise HTTPException(422, 'Mailverbindung, Postfach und tatsächliches Beispiel auswählen.')
        row = owned(db, UUID(chosen['account_id']), user)
        target(row['imap_target'], 'imap')
    elif kind == 'calendar' and chosen.get('calendar_id'):
        if not chosen.get('sample'):raise HTTPException(422,'Kalender und tatsächliches Beispiel auswählen.')
        calendar_rows(chosen,user,datetime.now(timezone.utc))
    elif kind == 'calendar':
        from .calendar import owned
        from .inbox import target
        if not chosen.get('account_id') or not chosen.get('calendar') or not chosen.get('sample'):
            raise HTTPException(422, 'Kalenderverbindung, Kalender und tatsächliches Beispiel auswählen.')
        row = owned(db, UUID(chosen['account_id']), user)
        target(row['target_id'], 'caldav')
    elif kind == 'service':
        from .service_access import owned
        if not chosen.get('service_id') or not chosen.get('sample_id'):
            raise HTTPException(422, 'Dienst einrichten und eine authentifizierte Beispielmeldung auswählen.')
        row = owned(db, UUID(chosen['service_id']), user)
        if row['revision'] != chosen.get('revision'):
            raise HTTPException(409, 'Die Dienstverbindung wurde geändert. Erneut auswählen und testen.')
        from .code_service_events import binding
        binding(db, row)
    elif kind == 'note':
        if source.get('ref', {}).get('kind') != 'note':
            raise HTTPException(422, 'Eine freigegebene Notes-Notiz als Beispiel auswählen.')
        if chosen.get('project_id'):
            from .project_collections import project, question_source_belongs
            project(db, UUID(chosen['project_id']))
            from .context import ContextRef
            if not question_source_belongs(db, UUID(chosen['project_id']), ContextRef(**source['ref'])):
                raise HTTPException(403, 'Die Beispielnotiz gehört nicht zum gewählten Projekt.')
        elif chosen.get('event') == 'created':
            raise HTTPException(422, 'Für neue Notizen ein Projekt als Quelle wählen. Die vorhandene Notiz ist nur das Testbeispiel.')


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def message(trigger, user):
    from .inbox import read_mail
    folder = trigger['mailbox']
    listed = read_mail(UUID(trigger['account_id']), user, folder=folder)
    chosen = trigger['sample']
    row = read_mail(UUID(trigger['account_id']), user, uid=chosen['uid'], validity=chosen['validity'], folder=folder)
    data=mail_data(row)
    return dict(proof=signature(dict(validity=listed['validity'],uid=row['uid'],data=data)), data=data)


def mail_data(row):
    return dict(message_id=str(row.get('reference_id','')), text=row.get('body', ''), sender=row['sender'], subject=row['subject'], recipient=row.get('to',''), attachment_names='\n'.join(a['name'] for a in row.get('attachments',[])), has_attachment=bool(row.get('attachments')))


def calendar_rows(trigger,user,now):
    from .calendar_external import read_view
    start=now.date()-timedelta(days=1);end=start+timedelta(days=90)
    rows=[];after=None
    with connection(user['id']) as db:
        while True:
            page=read_view(db,UUID(trigger['calendar_id']),start,end,after,user,trigger.get('timezone','UTC'),fresh=True)
            for value in page['items']:
                external=value.get('external') or {}
                rows.append(dict(value,uid=str(value['id']),path=external.get('path') or str(value['id']),etag=external.get('etag') or str(value['revision'])))
            if len(rows)>1000:raise HTTPException(413,'Mehr als 1000 Termine im Beobachtungszeitraum. Kalender eingrenzen.')
            if not page.get('next'):return rows
            after=UUID(str(page['next']))


def calendar(trigger, user):
    from .calendar import events
    now = datetime.now(timezone.utc)
    start = now.date() - timedelta(days=1)
    end = start + timedelta(days=90)
    rows = calendar_rows(trigger,user,now) if trigger.get('calendar_id') else events(UUID(trigger['account_id']), start, end, trigger['calendar'], user)
    selected = trigger['sample']
    row = next((v for v in rows if v['uid'] == selected['uid'] and v['start'] == selected['start']), None)
    if row is None:raise HTTPException(409, 'Das Terminbeispiel ist nicht mehr verfügbar. Neu auswählen.')
    return dict(proof=signature(row), data=calendar_data(row))


def calendar_data(row):
    return dict(text=row['title'] + '\n' + row.get('description', ''), subject=row['title'],start=row['start'],end=row['end'],location=row.get('location',''),attendees=row.get('attendees',[]),calendar_id=str(row.get('calendar_id','')),event_id=str(row.get('id','')))


def snapshot(db, source, user):
    chosen = source.get('trigger', {})
    checked(db, source, user)
    if chosen.get('kind') in ('message','calendar'):
        observed=message(chosen,user) if chosen['kind']=='message' else calendar(chosen,user)
        proof=dict(kind=chosen['kind'],signature=observed['proof'])
        if chosen['kind']=='message':proof['message_id']=observed['data']['message_id']
        return dict(data=observed['data'],proof=proof)
    if chosen.get('kind') == 'service':
        from .code_service_events import binding
        from .service_access import owned
        incoming=binding(db,owned(db,UUID(chosen['service_id']),user))
        row = db.execute('SELECT * FROM code_service_events WHERE id=%s AND service_id=%s AND service_revision=%s AND input_revision=%s', (UUID(chosen['sample_id']), UUID(chosen['service_id']),chosen['revision'],incoming['revision'])).fetchone()
        if not row:raise HTTPException(404, 'Diese Dienstmeldung ist nicht mehr in der freigegebenen Eingangsfassung verfügbar.')
        if chosen.get('event') and chosen['event']!=row['event']:
            raise HTTPException(422,'Die Beispielmeldung passt nicht zum Ereignisfilter.')
        return dict(data=dict(text=row['payload']['text'],event=row['event']),proof=dict(kind='service',signature=signature(dict(id=str(row['id']),event=row['event'],payload=row['payload'],input_revision=incoming['revision']))))
    return None


def sample(db,source,user):
    value=snapshot(db,source,user)
    return value['data'] if value else None


def check_snapshot(db,source,user,proof):
    if proof.get('message_id'):
        from .inbox_messages import message
        row=message(UUID(proof['message_id']),user)
        if (str(row['account_id'])!=source['trigger']['account_id']
            or signature(dict(validity=row['validity'],uid=row['uid'],data=mail_data(row)))!=proof['signature']):
            raise HTTPException(409,'Die Ereignisquelle wurde geändert. Erneut prüfen.')
        return
    current=snapshot(db,source,user)
    if not current or current['proof']!=proof:
        raise HTTPException(409,'Die Ereignisquelle wurde geändert. Erneut auswählen und vollständig testen.')
