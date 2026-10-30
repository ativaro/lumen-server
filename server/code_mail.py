"""Mail effects use Inbox's existing CAS, draft and attachment contracts."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid5
from fastapi import HTTPException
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


def current(run,user):
    from .inbox_messages import message
    proof=run['value'].get('remote_proof',{})
    identity=proof.get('message_id')
    if not identity:raise HTTPException(422,'Eine tatsächlich eingegangene Mail als Quelle auswählen.')
    row=message(UUID(identity),user)
    return row


def refresh(run,row):
    from .code_event_sources import mail_data,signature
    data=mail_data(row)
    run['value']['remote_proof']={'kind':'message','signature':signature(dict(validity=row['validity'],uid=row['uid'],data=data)),
        'message_id':str(row['reference_id']),'message_revision':row['reference_revision']}


def perform(db,run,node,previous,user,token):
    from .code_block_v3 import config
    from .inbox_messages import message,organize,OrganizationEdit
    from .inbox_actions import perform as act,MailAction,Selection
    value=validate(config(node),bound=True);row=current(run,user);identity=UUID(str(row['reference_id']));action=value['action']
    if run['testing']:return {**previous,'effect':dict(test=True,kind='mail_action',action=action)}
    if action in ('move','important','read','unread'):
        result=act(MailAction(operation_id=token,action='move' if action=='move' else 'star' if action=='important' else action,
            destination=value.get('folder'),messages=[Selection(id=identity,revision=row['reference_revision'])]),user)
        if result['state']!='accepted':raise HTTPException(409,result.get('detail') or 'Mailaktion unklar. Keine automatische Wiederholung.')
        refresh(run,message(identity,user))
        output=dict(id=str(identity),action=action)
    elif action in ('label','snooze'):
        changes={'revision':row['reference_revision']}
        if action=='label':changes['labels']=list(dict.fromkeys([*row.get('labels',[]),value['label']]))
        else:changes['snoozed_until']=(datetime.now(timezone.utc)+timedelta(minutes=value['minutes'])).isoformat()
        organize(identity,OrganizationEdit(**changes),user)
        refresh(run,message(identity,user));output=dict(id=str(identity),action=action)
    elif action=='reply':
        from .inbox_drafts import compose,draft,Draft
        seed=compose(identity,'reply',user)
        result=draft(Draft(id=token,account_id=row['account_id'],recipients=seed['recipients'],subject=seed['subject'][:200],
            body=previous.get('text',''),source_id=identity),user)
        output=dict(id=str(result['id']),action=action,state=result['state'])
    elif action=='attachments':
        from .inbox_incoming import copy,Copy
        attachments=row.get('attachments',[])
        if len(attachments)>20:raise HTTPException(422,'Mehr als 20 Anhänge. Bitte einzeln prüfen.')
        output=dict(action=action,files=[copy(identity,part['id'],Copy(operation_id=uuid5(token,str(part['id'])),target='drive'),user) for part in attachments])
    else:
        from .inbox_handoffs import handoff,Handoff
        output=handoff(identity,Handoff(operation_id=token,target='project',project_id=UUID(value['project_id']),project_revision=value['revision']),user)
    return {**previous,'effect':dict(kind='mail_action',**output)}
