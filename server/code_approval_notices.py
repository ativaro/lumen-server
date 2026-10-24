"""Decision cards point back to the persisted run, never contain its private input."""
from .content import personal_storage
from .notifications import publish


def update(db, run):
    if run['testing']:return
    value=run['value'];notice=value.get('approval_notice_id')
    if run['state']=='waiting_approval':
        if not notice:value['approval_epoch']=value.get('approval_epoch',0)+1
        key='code-approval:'+str(run['id'])+':'+str(value['approval_epoch'])
        value['approval_notice_id']=publish(db,run['owner_id'],personal_storage({'id':run['owner_id']}),
            'Eine Automation braucht deine Bestätigung',
            'Öffne den Durchlauf und prüfe Ergebnis, Quellen und folgende Aktionen. Bis dahin wird nichts fortgesetzt.',
            kind='decision',key=key,attention=True,origin={'kind':'code_run','id':str(run['id'])})
    elif notice:
        # Read/resolved remain separate; only this run's current decision is closed.
        row=db.execute('''UPDATE notifications SET resolved=true,attention=false,updated=clock_timestamp()
            WHERE id=%s AND user_id=%s AND origin->>'id'=%s AND NOT resolved RETURNING workspace_id''',
            (notice,run['owner_id'],str(run['id']))).fetchone()
        if row:
            from .content import event
            event(db,row['workspace_id'],'notification.changed',{'id':notice})
        value.pop('approval_notice_id',None)


def close_paused(db,identity):
    rows=db.execute("SELECT * FROM code_block_runs WHERE entry_id=%s AND state='paused' AND value ? 'approval_notice_id' FOR UPDATE",(identity,)).fetchall()
    from psycopg.types.json import Jsonb
    for row in rows:
        update(db,row)
        db.execute('UPDATE code_block_runs SET value=%s WHERE id=%s',(Jsonb(row['value']),row['id']))
