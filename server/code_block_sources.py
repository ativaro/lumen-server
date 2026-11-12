"""Python worker checks of typed v3 sources; event sources and run inputs are native."""
import hashlib
import json
from uuid import UUID
from fastapi import HTTPException
from .code_block_v3 import config
from .context import ContextRef,read
from .project_collections import project


def references(plan):
    result=[]
    for node in plan['nodes']:
        if node['kind']=='manual':
            value=config(node)
            if value['kind']=='file' and value.get('ref'):result.append(value['ref'])
        elif node['kind']=='read_file' and node['config']:result.append(config(node))
    return [ContextRef(**ref).model_dump(mode='json') for ref in result]


def folder_binding(db,source):
    chosen=source.get('trigger',{})
    if chosen.get('kind')!='folder':return None
    row=db.execute('SELECT id,data_owner,revision FROM file_folders WHERE id=%s AND NOT trashed',(UUID(chosen['folder_id']),)).fetchone()
    if not row:raise HTTPException(404,'Der Drive-Ordner ist nicht mehr freigegeben.')
    if row['revision']!=chosen['revision']:raise HTTPException(409,'Der Drive-Ordner wurde geändert. Bitte erneut auswählen und testen.')
    if chosen.get('recursive'):
        from .context import FOLDER_TREE
        descendants=db.execute(FOLDER_TREE+'SELECT id FROM source_folders LIMIT 1001',([row['id']],)).fetchall()
        if len(descendants)>1000:raise HTTPException(413,'Bis zu 1.000 freigegebene Unterordner auswählen.')
        row={**row,'folders':[v['id'] for v in descendants]}
    return row


def folder_file(db,folder,ref):
    folders=folder.get('folders',[folder['id']])
    row=db.execute("SELECT id,family,version,revision,sha256 FROM files WHERE id=%s AND data_owner=%s AND folder_id=ANY(%s::uuid[]) AND purpose='user' AND current AND NOT trashed",(UUID(ref['id']),folder['data_owner'],folders)).fetchone()
    if not row or row['version']!=ref['revision']:raise HTTPException(409,'Die ausgewählte Datei gehört nicht mehr in dieser Fassung zum Drive-Ordner.')
    return dict(id=str(row['id']),family=str(row['family']),revision=row['version'],file_revision=row['revision'],sha256=row['sha256'])


def project_value(db,ref,*,write=False,revisions=None):
    expected=(revisions or {}).get(ref['project_id'],ref.get('revision'))
    value=project(db,UUID(ref['project_id']),write=write,revision=expected)
    if value['archived']:raise HTTPException(409,'Das ausgewählte Projekt ist archiviert.')
    return value


def project_event(db,identity):
    return db.execute("SELECT coalesce(max(id),0) AS id FROM events WHERE project_id=%s AND kind='project.changed'",(UUID(str(identity)),)).fetchone()['id']


def project_events(db,plan):
    value=config(plan['nodes'][0])
    return {value['project_id']:project_event(db,value['project_id'])} if value['kind']=='project' else {}


def metadata_signature(rows):
    return hashlib.sha256(json.dumps(sorted(rows,key=lambda row:row['id']),sort_keys=True,separators=(',',':')).encode()).hexdigest()


def project_state(db,identity):
    from .projects import latest_runs
    items=db.execute("SELECT id,kind,done FROM project_items WHERE project_id=%s AND kind NOT IN ('project','initiative') AND NOT archived ORDER BY id",(identity,)).fetchall();runs=latest_runs(db,identity)
    rows=[]
    for item in items:
        run=runs.get(item['id'],{});manual=item['kind']=='manual'
        rows.append(dict(id=str(item['id']),kind=item['kind'],done=item['done'],task_id=str(run['id']) if not manual and run.get('id') else None,state=('completed' if item['done'] else 'open') if manual else run.get('state','open')))
    return dict(status='completed' if rows and all(row['state']=='completed' for row in rows) else 'open',signature=metadata_signature(rows),rows=rows)


def project_metadata(db,plan):
    value=config(plan['nodes'][0])
    return {value['project_id']:project_state(db,UUID(value['project_id']))['signature']} if value['kind']=='project' else {}


def device_grants(user,plan):
    if not user.get('device_id'):return
    from .devices import require
    require(user,'tasks');areas=set()
    from .code_app_access import REVISION
    # Bound Code principals already lock concrete source areas in effects(),
    # including the canonical Mobile notes/Desktop memory mapping.
    if REVISION not in user:
        for ref in references(plan):areas.add({'note':'memory','file':'artifacts','conversation':'tasks'}[ref['kind']])
    for node in plan['nodes']:
        if node['kind'] in ('project_note','create_task') or node['kind']=='manual' and config(node)['kind']=='project':areas.add('projects')
        elif node['kind']=='save_note':areas.add('notes')
        elif node['kind']=='save_file':areas.add('artifacts')
        elif node['kind']=='notify':areas.add('notifications')
        elif node['kind']=='mail_action':
            areas.add('inbox')
            action=config(node)['action']
            if action=='attachments':areas.add('drive')
            if action=='project':areas.add('projects')
    for area in sorted(areas):require(user,area)


def check(db,plan,user,*,destination=None,revisions=None,events=None,metadata=None,contents=None):
    from .code_app_access import effects
    effects(db,user,plan)
    device_grants(user,plan)
    source=config(plan['nodes'][0]);folder=folder_binding(db,source)
    if 'blocks' in source:
        from .code_content import resolve
        current=resolve(db,source['blocks'],user,since=contents['since'] if contents else None,until=contents['until'] if contents else None,metadata_only=True,destination=destination,zone=contents['zone'] if contents else source.get('trigger',{}).get('timezone','Europe/Zurich'))
        if contents and current['signature']!=contents['signature']:raise HTTPException(409,'Die ausgewählten Inhalte wurden während des Durchlaufs geändert. Bitte erneut prüfen.')
    if folder:folder_file(db,folder,source['ref'])
    for ref in references(plan):read(db,ref,metadata_only=True,destination=destination)
    projects={}
    for node in plan['nodes']:
        if node['kind']=='tool':
            from .code_library import record
            ref=config(node);tool=record(db,UUID(ref['id']))
            if tool['kind']!='tool' or tool['archived'] or tool['revision']!=ref['revision']:raise HTTPException(409,'Das gewählte Werkzeug wurde geändert. Neu auswählen und testen.')
        if node['kind'] in ('project_note','create_task') or node['kind']=='mail_action' and config(node)['action']=='project':projects[config(node)['project_id']]=True
        elif node['kind']=='manual' and config(node)['kind']=='project':projects.setdefault(config(node)['project_id'],False)
    # Opposite source/target projects still take one sorted collection lock order.
    for identity,write in sorted(projects.items()):
        project(db,UUID(identity),write=write)
        if not write:db.execute('SELECT id FROM project_collections WHERE id=%s FOR SHARE',(UUID(identity),)).fetchone()
    for node in plan['nodes']:
        if node['kind']=='manual' and config(node)['kind']=='project':project_value(db,config(node),revisions=revisions)
        elif node['kind']=='mail_action' and config(node)['action']=='project':project_value(db,config(node),write=True,revisions=revisions)
        elif node['kind']=='project_note':project_value(db,config(node),write=True,revisions=revisions)
        elif node['kind']=='create_task':
            target=config(node);info=project(db,UUID(target['project_id']),write=True)
            parent=db.execute("SELECT title FROM project_items WHERE id=%s AND project_id=%s AND kind='initiative' AND NOT archived",(UUID(target['parent_id']),info['id'])).fetchone()
            if info['archived'] or not parent:raise HTTPException(409,'Bitte ein verfügbares Vorhaben wählen.')
    if events is not None and project_events(db,plan)!=events:raise HTTPException(409,'Das ausgewählte Projekt wurde nach dem Start geändert. Bitte neu prüfen.')
    if metadata is not None and project_metadata(db,plan)!=metadata:raise HTTPException(409,'Der Aufgabenstatus im ausgewählten Projekt wurde nach dem Start geändert. Bitte neu prüfen.')
