"""Mail action shapes for the remaining Python editors; mail effects are native."""
from uuid import UUID
from .mail_transport import folder_name


def validate(value, *, bound=False):
    if not isinstance(value,dict):raise ValueError('Eine Mailaktion auswählen.')
    action=value.get('action')
    fields={'move':{'folder'},'label':{'label'},'important':set(),'read':set(),'unread':set(),
            'snooze':{'minutes'},'reply':set(),'attachments':set(),'project':{'project_id','revision'}}
    if not isinstance(action,str) or action not in fields or set(value)!={'action',*fields[action]}:raise ValueError('Ungültige Mailaktion.')
    if action=='move' and (bound or value['folder']):folder_name(value['folder'])
    if action=='label' and (bound or value['label']) and (not isinstance(value['label'],str) or not value['label'].strip() or len(value['label'])>100 or any(ord(c)<32 for c in value['label'])):raise ValueError('Ein gültiges Label wählen.')
    if action=='snooze' and (type(value['minutes']) is not int or not 1<=value['minutes']<=43200):raise ValueError('Vorlauf: 1 bis 43.200 Minuten.')
    if action=='project':
        if bound or value['project_id']:UUID(value['project_id'])
        if type(value['revision']) is not int or value['revision']<(1 if bound else 0):raise ValueError('Projektfassung fehlt.')
    return value
