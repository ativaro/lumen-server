"""Typed v3 inputs use the common reader and existing project permissions."""
import hashlib
import json
from datetime import datetime
from pathlib import PurePath
from uuid import UUID
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from .code_block_v3 import config,source as source_shape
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


def configured(plan):
    value=source_shape(config(plan['nodes'][0]))
    if 'blocks' in value:
        for block in value['blocks']:
            if block['kind']=='text' and not block['text'].strip() or block['kind']=='sources' and not block.get('refs') or block['kind']=='conversations' and not block.get('ids') or block['kind'] in ('tasks','inbox_tasks') and block['scope']=='selected' and not block.get('ids'):
                raise ValueError('Bitte den Inhalt jedes Bausteins auswählen.')
    if value['kind']=='file' and not value.get('ref'):raise ValueError('Bitte eine Quelle auswählen.')
    if value.get('trigger',{}).get('kind')=='folder' and not value['trigger']['folder_id']:raise ValueError('Bitte einen Drive-Ordner auswählen.')
    if value['kind']=='project' and (not value.get('project_id') or not value.get('revision')):raise ValueError('Bitte eine Projektfassung auswählen.')
    for node in plan['nodes']:
        kind=node['kind']
        if kind=='tool' and not node['config']:raise ValueError('Ein gespeichertes Werkzeug auswählen.')
        if kind=='mail_action':
            from .code_mail import validate
            validate(config(node),bound=True)
        if kind=='read_file':ContextRef(**config(node))
        elif kind in ('ai','ai_check','agent') and not node['config'].strip():raise ValueError('Bitte den KI-Auftrag beschreiben.')
        elif kind=='save_file':
            from .files import FolderName
            FolderName(name=node['config'])
            if not node['config'].lower().endswith('.txt'):raise ValueError('Ergebnisdatei: bitte einen Namen mit .txt wählen.')
        elif kind=='project_note':
            target=config(node)
            if not target.get('project_id') or not target.get('revision'):raise ValueError('Bitte eine Projektfassung auswählen.')
        elif kind=='create_task':
            target=config(node)
            if set(target)!={'project_id','parent_id'}:raise ValueError('Bitte ein Vorhaben im Zielprojekt auswählen.')
            UUID(target['project_id']);UUID(target['parent_id'])
    return plan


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
    from .code_event_sources import checked
    checked(db,source,user)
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


def input_value(db,node,user,*,revisions=None,contents=None):
    value=config(node);kind=value['kind'];now=datetime.now(ZoneInfo(value.get('trigger',{}).get('timezone','Europe/Zurich')))
    result=dict(weekday=now.weekday(),hour=now.hour,success=True)
    from .code_event_sources import sample
    remote=sample(db,value,user) if value.get('trigger',{}).get('kind') in ('message','calendar','service') else None
    if remote is not None:return {**result,**remote}
    if 'blocks' in value:
        if contents is None:
            from .code_content import resolve
            contents=resolve(db,value['blocks'],user)
        if kind=='project':
            current=project_value(db,value,revisions=revisions)
            result.update(project_id=str(current['id']),project_status=project_state(db,current['id'])['status'])
        elif kind=='file':
            ref=value['ref'];meta=read(db,ref,metadata_only=True)
            result.update(filename=meta['title'],extension=PurePath(meta['title']).suffix.lower().lstrip('.'))
            row=db.execute('SELECT size FROM files WHERE id=%s AND NOT trashed',(UUID(ref['id']),)).fetchone()
            result['size']=row['size'] if row else 0
        sources=[{**g,'count':len(g['items']),'items':[]} if g['kind']=='inbox_tasks' and len(g['items'])>20 else g for g in contents['groups']]
        return {**result,'text':contents['text'],'content_signature':contents['signature'],'content_sources':sources,'source_projects':contents['projects']}
    if kind=='file':return {**result,**file_value(db,value['ref'])}
    if kind=='project':
        current=project_value(db,value,revisions=revisions)
        state=project_state(db,current['id'])
        return {**result,'text':current['title']+'\n\n'+current['notes'],'project_id':str(current['id']),'project_status':state['status'],'project_revision':current['revision'],'project_event':project_event(db,current['id']),'project_metadata':state['signature']}
    return {**result,**{key:item for key,item in value.items() if key in ('text','sender','recipient','subject','attachment_names','has_attachment')}}


def file_value(db,ref):
    value=read(db,ref)
    result=dict(text=value['text'],filename=value['title'],extension='',size=len(value['text'].encode()),source_ref=ref)
    if ref['kind']=='file':
        row=db.execute('SELECT name,size FROM files WHERE id=%s AND NOT trashed',(UUID(ref['id']),)).fetchone()
        if not row:raise HTTPException(404,'Die Kontextdatei ist nicht mehr freigegeben.')
        result.update(filename=row['name'],extension=PurePath(row['name']).suffix.lower().lstrip('.'),size=row['size'])
    if value.get('evidence'):result['evidence']=value['evidence']
    return result


def project_audience(db,plan,target,contents=None):
    recipients=db.execute('SELECT user_id FROM project_collection_members WHERE project_id=%s UNION SELECT owner_id AS user_id FROM project_collections WHERE id=%s',(target,target)).fetchall()
    for ref in references(plan)+([r for r in contents['refs'] if r['kind']!='url'] if contents else []):
        table={'note':'documents','file':'files','conversation':'tasks'}[ref['kind']]
        row=db.execute('SELECT data_owner FROM '+table+' WHERE id=%s',(UUID(ref['id']),)).fetchone()
        if not row:raise HTTPException(403,'Quelle nicht mehr freigegeben.')
        for member in recipients:
            if not db.execute('SELECT 1 FROM lumen_data_members(%s) WHERE user_id=%s',(row['data_owner'],member['user_id'])).fetchone():raise HTTPException(403,'Eine Quelle ist nicht für alle Projektmitglieder freigegeben.')
    source=config(plan['nodes'][0])
    if contents:
        for member in recipients:
            for identity in contents['projects']:
                if not db.execute('SELECT 1 FROM project_collections WHERE id=%s AND (owner_id=%s OR EXISTS(SELECT 1 FROM project_collection_members WHERE project_id=%s AND user_id=%s))',(UUID(identity),member['user_id'],UUID(identity),member['user_id'])).fetchone():raise HTTPException(403,'Das Quellprojekt ist nicht für alle Zielprojektmitglieder freigegeben.')
            for ref in contents['refs']:
                if ref['kind']=='url' and not db.execute('SELECT 1 FROM project_web_links w CROSS JOIN LATERAL lumen_data_members(w.data_owner) m WHERE w.id=%s AND m.user_id=%s',(UUID(ref['id']),member['user_id'])).fetchone():raise HTTPException(403,'Die Webadresse ist nicht für alle Zielprojektmitglieder freigegeben.')
    if source['kind']=='project':
        for member in recipients:
            if not db.execute('SELECT 1 FROM project_collections WHERE id=%s AND (owner_id=%s OR EXISTS(SELECT 1 FROM project_collection_members WHERE project_id=%s AND user_id=%s))',(UUID(source['project_id']),member['user_id'],UUID(source['project_id']),member['user_id'])).fetchone():raise HTTPException(403,'Das Quellprojekt ist nicht für alle Zielprojektmitglieder freigegeben.')


def labels(db,plan,user,contents=None):
    check(db,plan,user,contents=contents);result=[]
    for node in plan['nodes']:
        kind=node['kind'];label=node['config']
        if kind=='manual':
            value=config(node)
            if 'blocks' in value:
                from .code_content import resolve
                result_value=contents or resolve(db,value['blocks'],user,metadata_only=True,zone=value.get('trigger',{}).get('timezone','Europe/Zurich'))
                label='\n'.join(group['kind']+': '+', '.join(x.get('title','Eigener Text') for x in group['items']) for group in result_value['groups'])
            elif value.get('trigger',{}).get('kind')=='message':
                from .inbox import owned
                from .mail_transport import folder_name
                chosen=value['trigger'];label=owned(db,UUID(chosen['account_id']),user)['title']+' · '+folder_name(chosen['mailbox']).decode('utf-8',errors='replace')+' · '+str(chosen['sample']['uid'])
            elif value['kind']=='file':label=read(db,value['ref'],metadata_only=True)['title']+' · v'+str(value['ref']['revision'])
            elif value['kind']=='project':label=project_value(db,value)['title']+' · v'+str(value['revision'])
        elif kind=='read_file':
            ref=config(node);label=read(db,ref,metadata_only=True)['title']+' · v'+str(ref['revision'])
        elif kind in ('project_note','create_task'):
            value=config(node);label=project(db,UUID(value['project_id']))['title']
            if kind=='project_note':label+=' · v'+str(value['revision'])
        elif kind=='tool':
            from .code_library import record
            label=record(db,UUID(config(node)['id']))['title']+' · v'+str(config(node)['revision'])
        elif kind=='mail_action':
            value=config(node);action=value['action']
            names={'move':'In Ordner verschieben','label':'Label hinzufügen','important':'Wichtig markieren','read':'Als gelesen markieren','unread':'Als ungelesen markieren','snooze':'Später vorlegen','reply':'Antwortentwurf vorbereiten','attachments':'Anhänge in Drive ablegen','project':'Im Projekt verknüpfen'}
            label=names[action]
            if action=='project':label+=' · '+project(db,UUID(value['project_id']))['title']
            elif action=='label':label+=' · '+value['label']
            elif action=='snooze':label+=' · '+str(value['minutes'])+' min'
            elif action=='move':
                from .mail_transport import folder_name
                label+=' · '+folder_name(value['folder']).decode('utf-8',errors='replace')
        elif kind=='save_file':label='Persönliche Dateien · '+label
        elif kind=='save_note':label='Lumen Notes · '+(label or node['title'])
        elif kind=='notify':label='Persönliche Lumen-Benachrichtigungen'
        result.append(label)
    return result
