"""Event trigger shapes for the remaining Python editors; reads and checks are native."""
import json
from uuid import UUID
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError

from fastapi import HTTPException


KINDS = ('message', 'calendar', 'note', 'service')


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
