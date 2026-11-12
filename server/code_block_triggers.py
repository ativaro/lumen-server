"""Trigger reset on Python edits and the background fence of Python worker guards; the clock is native."""
from fastapi import HTTPException
from .code_block_v3 import config
from . import code_block_sources as sources
from .code_app_access import REVISION


def configure(db,item):
    db.execute('''INSERT INTO code_block_triggers(entry_id,owner_id,entry_revision) VALUES(%s,%s,%s)
      ON CONFLICT(entry_id) DO UPDATE SET entry_revision=excluded.entry_revision,
      revision=code_block_triggers.revision+1,enabled=false,test_run_id=NULL,device_id=NULL,device_revision=NULL,desktop_bound=false,next_run=NULL,observed='{}',error='',updated=now()''',(item['id'],item['owner_id'],item['revision']))
    db.execute("UPDATE code_block_runs SET state='paused',revision=revision+1,updated=now() WHERE entry_id=%s AND state IN ('running','waiting_approval')",(item['id'],))
    from .code_approval_notices import close_paused
    close_paused(db,item['id'])


def fence(db,run):
    if not run['value'].get('event',{}).get('background'):return
    row=db.execute('SELECT enabled,entry_revision,revision,device_id,device_revision,desktop_bound FROM code_block_triggers WHERE entry_id=%s'+(' FOR SHARE' if REVISION in run['value'] else ''),(run['entry_id'],)).fetchone()
    if not row or not row['enabled'] or row['entry_revision']!=run['entry_revision']:raise HTTPException(409,'Auslöser pausiert oder geändert. Keine weiteren Aktionen ausführen.')
    if REVISION in run['value'] and (not row['desktop_bound'] or type(row['device_revision']) is not int or row['device_revision']<1 or row['device_revision']!=run['value'][REVISION] or str(row['device_id'])!=run['value'].get('device_id') or row['revision']!=run['value']['event']['trigger_revision']):
        raise HTTPException(409,'Die ursprüngliche automatische Code-Freigabe wurde geändert.')
    if run['value']['event']['kind']=='folder':
        source=config(run['value']['plan']['nodes'][0]);folder=sources.folder_binding(db,source)
        observed=run['value']['event']['observed'];current=sources.folder_file(db,folder,source['ref'])
        if observed['folder_id']!=str(folder['id']) or any(observed[key]!=value for key,value in current.items()):
            raise HTTPException(409,'Die ausgelöste Datei wurde geändert. Keine weiteren Aktionen ausführen.')
