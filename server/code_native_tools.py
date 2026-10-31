"""Project capabilities, separate from general account-wide Lumen tools."""
from fastapi import HTTPException
from .code_runtime_client import request

NAMES = {'lumen_code_material_read', 'lumen_code_ports', 'lumen_code_process_start', 'lumen_code_process_status',
         'lumen_code_process_stop', 'lumen_code_result', 'lumen_code_git'}
BROWSER_TOOLS={'lumen_browser_sessions','lumen_browser_start','lumen_browser_tools','lumen_browser_call','lumen_browser_close'}


def scope(task, name):
    native = task.get('_code_project') is True
    if name in BROWSER_TOOLS:
        if native and task.get('_code_mode')=='plan':raise HTTPException(403,'Zum Bedienen externer Browser bitte Bauen wählen.')
        return
    if name != 'lumen_wait' and (name in NAMES) != native:
        raise HTTPException(403, 'Dieses Werkzeug gehört nicht zum aktuellen Code-Projekt.')
    if native and task.get('_code_mode') == 'plan' and name not in ('lumen_code_material_read', 'lumen_code_process_status'):
        raise HTTPException(403, 'Planen liest nur Projektdateien und ausgewählte Lumen-Materialien.')


def runtime(task, method, path, body=None):
    from .db import connection
    from .code_project_access import task_origin
    with connection(task['actor_id']) as db:
        if not task_origin(db, task['id']):
            raise HTTPException(403, 'Kein aktiver Code-Auftrag.')
        turn = db.execute('SELECT entry_id FROM code_native_turns WHERE task_id=%s', (task['id'],)).fetchone()
    return request(task['actor_id'], turn['entry_id'], method, path, body)
