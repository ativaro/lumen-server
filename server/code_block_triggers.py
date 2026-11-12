"""The background fence of Python worker guards; trigger resets and the clock are native."""
from fastapi import HTTPException
from .code_block_v3 import config
from . import code_block_sources as sources
from .code_app_access import REVISION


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
