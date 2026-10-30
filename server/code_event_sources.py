"""Selected, permission-checked event inputs for the existing v3 runner."""
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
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


def message(trigger, user, sample=False, previous=None):
    from .inbox import read_mail
    folder = trigger['mailbox']
    listed = read_mail(UUID(trigger['account_id']), user, folder=folder)
    prior = previous or {}
    if prior and prior.get('validity') != listed['validity']:
        raise HTTPException(409, 'Das Postfach wurde erneuert. Erneut testen und freigeben.')
    if sample:
        chosen = trigger['sample']
        row = read_mail(UUID(trigger['account_id']), user, uid=chosen['uid'], validity=chosen['validity'], folder=folder)
        data=mail_data(row)
        return dict(key=str(row['uid']), proof=signature(dict(validity=listed['validity'],uid=row['uid'],data=data)),validity=listed['validity'], high=row['uid'], sample=dict(uid=row['uid'],validity=listed['validity']), data=data)
    high = max([v['uid'] for v in listed['messages']] + [prior.get('high', 0)])
    if previous is None:return dict(validity=listed['validity'], high=high)
    # Do not silently miss a burst beyond the transport's bounded page.
    rows = listed['messages']; before = listed['before']
    while before and rows and rows[-1]['uid'] > prior['high']:
        if len(rows) >= 300:raise HTTPException(409, 'Mehr als 300 neue Nachrichten. Postfach prüfen und erneut freigeben.')
        page = read_mail(UUID(trigger['account_id']), user, before=before, folder=folder)
        if page['validity'] != listed['validity']:raise HTTPException(409, 'Das Postfach wurde erneuert.')
        rows += page['messages']; before = page['before']
    fresh = sorted((v for v in rows if v['uid'] > prior['high']), key=lambda v:v['uid'])
    for row in fresh:
        data = mail_data(row)
        if trigger.get('sender', '').casefold() not in data['sender'].casefold():continue
        actual = read_mail(UUID(trigger['account_id']), user, uid=row['uid'], validity=listed['validity'], folder=folder)
        data=mail_data(actual)
        return dict(key=str(row['uid']), proof=signature(dict(validity=listed['validity'],uid=row['uid'],data=data)),validity=listed['validity'], high=row['uid'], sample=dict(uid=row['uid'],validity=listed['validity']), data=data)
    return dict(validity=listed['validity'], high=high)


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


def calendar(trigger, user, sample=False, previous=None, now=None):
    from .calendar import events
    now = now or datetime.now(timezone.utc)
    start = now.date() - timedelta(days=1)
    end = start + timedelta(days=90)
    rows = calendar_rows(trigger,user,now) if trigger.get('calendar_id') else events(UUID(trigger['account_id']), start, end, trigger['calendar'], user)
    known = (previous or {}).get('known', {})
    mode = trigger.get('event', 'upcoming')
    def identity(row):
        return json.dumps([row['uid'],row['start']],separators=(',',':')) if mode=='upcoming' else row['uid']
    def fingerprint(row):
        if mode!='upcoming' and row.get('recurring'):
            if not row.get('etag'):raise HTTPException(422,'Für Serienänderungen muss der Kalender eine Ereignisfassung (ETag) liefern.')
            return signature(dict(uid=row['uid'],path=row['path'],etag=row['etag']))
        return signature(row)
    current = {identity(row):fingerprint(row) for row in rows}
    if sample:
        selected = trigger['sample']
        row = next((v for v in rows if v['uid'] == selected['uid'] and v['start'] == selected['start']), None)
        if row is None:raise HTTPException(409, 'Das Terminbeispiel ist nicht mehr verfügbar. Neu auswählen.')
        return dict(key=signature(row),proof=signature(row),known=current, sample=dict(uid=row['uid'],start=row['start']), data=calendar_data(row))
    if previous is None:return dict(known=current, fired=[],checked_at=now.isoformat())
    fired = set(previous.get('fired', []))
    for row in rows:
        key = identity(row); observed_fingerprint = current[key]
        if mode == 'upcoming':
            when = datetime.fromisoformat(row['start']) if len(row['start']) > 10 else datetime.combine(date.fromisoformat(row['start']), datetime.min.time(), ZoneInfo(trigger.get('timezone','UTC')))
            if when.tzinfo is None:raise HTTPException(422, 'Der Termin braucht eine Zeitzone.')
            due=when-timedelta(minutes=trigger.get('minutes',30))
            last=datetime.fromisoformat(previous.get('checked_at',now.isoformat()))
            occurrence='upcoming:'+key
            matches = max(last,now-timedelta(hours=24)) < due <= now and occurrence not in fired and observed_fingerprint not in fired
        else:matches = key not in known if mode == 'created' else key in known and known[key] != observed_fingerprint
        if matches:
            fired.add(occurrence if mode=='upcoming' else observed_fingerprint)
            # Keep unconsumed changes in the previous baseline for the next tick.
            accepted = {**known, key:observed_fingerprint}
            return dict(key=signature(occurrence) if mode=='upcoming' else observed_fingerprint,proof=signature(row),known=accepted, fired=sorted(fired)[-1000:], checked_at=previous.get('checked_at',now.isoformat()),sample=dict(uid=row['uid'],start=row['start']), data=calendar_data(row))
    return dict(known=current, fired=sorted(fired)[-1000:],checked_at=now.isoformat())


def calendar_data(row):
    return dict(text=row['title'] + '\n' + row.get('description', ''), subject=row['title'],start=row['start'],end=row['end'],location=row.get('location',''),attendees=row.get('attendees',[]),calendar_id=str(row.get('calendar_id','')),event_id=str(row.get('id','')))


def snapshot(db, source, user):
    chosen = source.get('trigger', {})
    checked(db, source, user)
    if chosen.get('kind') in ('message','calendar'):
        observed=message(chosen,user,sample=True) if chosen['kind']=='message' else calendar(chosen,user,sample=True)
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


def observe(db, source, user, previous=None, now=None):
    trigger=source['trigger'];kind=trigger['kind']
    checked(db,source,user)
    if kind=='message':return message(trigger,user,previous=previous)
    if kind=='calendar':return calendar(trigger,user,previous=previous,now=now)
    if kind=='service':
        from .code_service_events import binding
        from .service_access import owned
        incoming=binding(db,owned(db,UUID(trigger['service_id']),user))
        high=db.execute('SELECT coalesce(max(sequence),0) AS n FROM code_service_events WHERE service_id=%s AND service_revision=%s AND input_revision=%s',(UUID(trigger['service_id']),trigger['revision'],incoming['revision'])).fetchone()['n']
        if previous is None:return dict(sequence=high,input_revision=incoming['revision'])
        if previous.get('input_revision')!=incoming['revision']:raise HTTPException(409,'Der Ereignisschlüssel wurde geändert. Erneut testen und freigeben.')
        row=db.execute('''SELECT * FROM code_service_events WHERE service_id=%s AND service_revision=%s AND input_revision=%s
            AND sequence>%s AND (%s='' OR event=%s) ORDER BY sequence LIMIT 1''',(UUID(trigger['service_id']),trigger['revision'],incoming['revision'],previous['sequence'],trigger.get('event',''),trigger.get('event',''))).fetchone()
        return dict(sequence=row['sequence'],key=str(row['id']),sample_id=str(row['id']),input_revision=incoming['revision'],proof=signature(dict(id=str(row['id']),event=row['event'],payload=row['payload'],input_revision=incoming['revision']))) if row else dict(sequence=high,input_revision=incoming['revision'])
    if trigger.get('event')=='created' and trigger.get('project_id'):
        now=now or datetime.now(timezone.utc)
        if previous is None:return dict(since=now.isoformat(),seen=[])
        rows=db.execute('''SELECT d.id,d.revision FROM documents d JOIN project_collection_links l
            ON l.kind='note' AND l.resource_id=d.id JOIN events e ON e.payload->>'id'=d.id::text
            AND e.kind='document.changed' AND e.payload->>'kind'='note' AND e.payload->>'revision'='1'
            WHERE l.project_id=%s AND d.kind='note' AND NOT d.deleted AND d.ai_allowed AND e.created>%s
            GROUP BY d.id ORDER BY min(e.id),d.id LIMIT 1001''',
            (UUID(trigger['project_id']),previous['since'])).fetchall()
        if len(rows)>1000:raise HTTPException(413,'Mehr als 1.000 neue Projekt-Notizen. Quelle erneut prüfen und freigeben.')
        from .context import read
        for row in rows:
            if str(row['id']) in previous['seen']:continue
            ref=dict(kind='note',id=str(row['id']),revision=row['revision'],mode='reference')
            try:read(db,ref,metadata_only=True)
            except HTTPException:continue
            return dict(since=previous['since'],seen=[*previous['seen'],str(row['id'])],key=str(row['id'])+':created',ref=ref)
        return dict(since=previous['since'],seen=previous['seen'])
    high=db.execute('SELECT coalesce(max(id),0) AS n FROM events').fetchone()['n']
    if previous is None:return dict(event_id=high)
    rows=db.execute('''SELECT id,payload FROM events WHERE id>%s AND id<=%s AND kind='document.changed'
        AND payload->>'kind'='note' ORDER BY id LIMIT 100''',(previous['event_id'],high)).fetchall()
    cursor=previous['event_id']
    from .context import ContextRef,read
    for event in rows:
        cursor=event['id']
        try:identity=UUID(event['payload'].get('id',''))
        except (ValueError,TypeError):continue
        row=db.execute("SELECT id,revision FROM documents WHERE id=%s AND kind='note' AND NOT deleted AND ai_allowed",(identity,)).fetchone()
        if not row:continue
        if trigger.get('event','changed')=='created' and (event['payload'].get('revision')!=1 or row['revision']!=1):continue
        ref=dict(kind='note',id=str(identity),revision=row['revision'],mode='reference')
        if trigger.get('project_id'):
            from .project_collections import question_source_belongs
            if not question_source_belongs(db,UUID(trigger['project_id']),ContextRef(**ref)):continue
        elif str(identity)!=source['ref']['id']:continue
        try:read(db,ref,metadata_only=True)
        except HTTPException:continue
        return dict(event_id=cursor,key=str(identity)+':'+str(row['revision']),ref=ref)
    return dict(event_id=cursor if len(rows)==100 else high)
