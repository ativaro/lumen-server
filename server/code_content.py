"""Explicit content selections for Code; every read retains its normal authority."""
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from .context import read, ensure_audience
from .project_collections import project, grant

KINDS = {'inbox_tasks', 'tasks', 'conversations', 'sources', 'changes', 'text'}


def validate(blocks):
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 6:
        raise ValueError('Ein bis sechs Inhaltsbausteine auswählen.')
    for block in blocks:
        if not isinstance(block, dict) or block.get('kind') not in KINDS:
            raise ValueError('Unbekannter Inhaltsbaustein.')
        kind = block['kind']
        keys = {'kind', 'text'} if kind == 'text' else {'kind', 'project_id', 'scope', 'ids', 'refs'}
        if set(block) - keys:
            raise ValueError('Unbekannte Inhaltsfelder.')
        if kind == 'text':
            if not isinstance(block.get('text'), str) or len(block['text']) > 8000 or '\0' in block['text']:
                raise ValueError('Ungültiger Inhaltstext.')
            continue
        if block.get('project_id') is not None:
            if not isinstance(block['project_id'], str):raise ValueError('Ungültiges Quellprojekt.')
            UUID(block['project_id'])
        if kind == 'inbox_tasks' and block.get('project_id') is not None:raise ValueError('Persönliche Inbox-Aufgaben haben kein Quellprojekt.')
        scopes = {'inbox_tasks': {'open', 'due', 'selected'}, 'tasks': {'open', 'due', 'selected'}, 'conversations': {'new', 'all'}, 'sources': {'selected'}, 'changes': {'new'}}
        if block.get('scope') not in scopes[kind]:raise ValueError('Einen verfügbaren Inhaltsumfang wählen.')
        ids = block.get('ids', [])
        if not isinstance(ids, list) or len(ids) > 20 or any(not isinstance(x, str) for x in ids):raise ValueError('Höchstens zwanzig konkrete Inhalte auswählen.')
        for identity in ids:UUID(identity)
        if len(ids) != len(set(ids)):raise ValueError('Ein Inhalt wurde mehrfach ausgewählt.')
        refs = block.get('refs', [])
        if not isinstance(refs, list) or len(refs) > 20:raise ValueError('Höchstens zwanzig Quellen auswählen.')
        for ref in refs:
            if not isinstance(ref, dict) or set(ref) != {'kind', 'id'} or ref.get('kind') not in ('note', 'file', 'url') or not isinstance(ref['id'], str):raise ValueError('Ungültige Inhaltsquelle.')
            UUID(ref['id'])
        if len({(x['kind'], x['id']) for x in refs}) != len(refs):raise ValueError('Eine Quelle wurde mehrfach ausgewählt.')
        if kind != 'sources' and refs or kind in ('sources', 'changes') and ids:raise ValueError('Inhaltsauswahl passt nicht zum Baustein.')
    return blocks


def matches_task(row, scope, ids=(), *, today=None):
    if scope == 'selected':return str(row['id']) in ids
    if row['state'] == 'completed':return False
    if scope == 'open':return True
    today = today or date.today()
    return row.get('due') is not None and today <= row['due'] <= today + timedelta(days=7)


def signature(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str, separators=(',', ':')).encode()).hexdigest()


def project_ids(blocks):
    return sorted({b['project_id'] for b in blocks if b.get('project_id')})


def tasks(db, user, project_id=None):
    grant(user, 'project_task')
    return db.execute("""SELECT i.id,i.project_id,i.title,i.notes,i.goal,i.due,i.revision,
        greatest(i.updated,r.updated) AS updated,
        CASE WHEN i.done THEN 'completed' ELSE coalesce(r.state,'open') END AS state
        FROM project_items i JOIN project_collections p ON p.id=i.project_id
        LEFT JOIN LATERAL (SELECT state,updated FROM lumen_project_run_states(i.project_id) WHERE item_id=i.id) r ON true
        WHERE i.kind NOT IN ('project','initiative') AND NOT i.archived AND NOT p.archived
        AND ((%s::uuid IS NOT NULL AND i.project_id=%s) OR (%s::uuid IS NULL AND p.owner_id=%s))
        ORDER BY i.updated DESC,i.id LIMIT 1001""", (project_id, project_id, project_id, user['id'])).fetchall()


def inbox_tasks(db,user):
    from .inbox import task_lock
    task_lock(db,user)
    return db.execute("SELECT id,title,due,revision,updated,CASE WHEN done THEN 'completed' ELSE 'open' END AS state FROM inbox_tasks WHERE state='ready' AND NOT trashed ORDER BY due NULLS LAST,created,id LIMIT 501").fetchall()


def catalog(db, user, kind, project_id=None, offset=0):
    if kind=='inbox_tasks' and project_id:raise HTTPException(422,'Persönliche Aufgaben haben kein Quellprojekt.')
    if kind == 'projects':
        grant(user,'project_task')
        rows=db.execute('SELECT id,title,revision FROM project_collections WHERE NOT archived ORDER BY updated DESC,id LIMIT 51 OFFSET %s',(offset,)).fetchall()
        return dict(items=rows[:50],next_offset=offset+50 if len(rows)>50 else None)
    if project_id:
        grant(user, 'project_task')
        if project(db, UUID(str(project_id)))['archived']:raise HTTPException(409, 'Das Quellprojekt ist archiviert.')
    if kind == 'inbox_tasks':
        rows = inbox_tasks(db,user)
        return dict(items=rows[offset:offset+50],next_offset=offset+50 if len(rows)>offset+50 else None)
    if kind == 'tasks':
        rows = tasks(db, user, project_id)
        return dict(items=rows[offset:offset+50], next_offset=offset+50 if len(rows)>offset+50 else None)
    if kind == 'conversations':
        grant(user, 'conversation')
        rows = db.execute("""SELECT * FROM (SELECT DISTINCT ON (t.conversation_id)
          t.conversation_id AS id,t.title,t.created AS updated FROM tasks t
          WHERE t.kind='assistant' AND t.state='completed' AND NOT t.dismissed AND t.conversation_id IS NOT NULL
          AND ((%s::uuid IS NULL AND t.actor_id=%s) OR EXISTS(SELECT 1 FROM project_collection_links l
          WHERE l.project_id=%s AND l.kind='conversation' AND l.resource_id=t.conversation_id))
          ORDER BY t.conversation_id,t.created DESC,t.id DESC) c ORDER BY updated DESC,id LIMIT 51 OFFSET %s""",
          (project_id, user['id'], project_id, offset)).fetchall()
    elif kind == 'sources':
        from .context import source_metadata
        # The ordinary source reader remains the eligibility authority, including Notes opt-out.
        rows = db.execute("""SELECT * FROM (
          SELECT d.id,'note' AS kind,d.title,d.revision,d.updated FROM documents d
          WHERE d.kind='note' AND NOT d.deleted AND ((%s::uuid IS NULL AND d.author_id=%s) OR EXISTS(
            SELECT 1 FROM project_collection_links l WHERE l.project_id=%s AND l.kind='note' AND l.resource_id=d.id))
          UNION ALL SELECT f.id,'file',f.name,f.version,f.updated FROM files f WHERE f.purpose='user' AND f.current AND NOT f.trashed
          AND ((%s::uuid IS NULL AND f.author_id=%s) OR EXISTS(SELECT 1 FROM project_collection_links l JOIN files a ON a.id=l.resource_id
            WHERE l.project_id=%s AND l.kind='file' AND a.family=f.family AND a.data_owner=f.data_owner AND NOT a.trashed))
          UNION ALL SELECT w.id,'url',w.title,w.revision,w.updated FROM project_web_links w
          WHERE ((%s::uuid IS NULL AND w.owner_id=%s) OR EXISTS(SELECT 1 FROM project_collection_links l
            WHERE l.project_id=%s AND l.kind='url' AND l.resource_id=w.id))) s
          ORDER BY updated DESC,kind,id LIMIT 51 OFFSET %s""",
          (project_id,user['id'],project_id,project_id,user['id'],project_id,project_id,user['id'],project_id,offset)).fetchall()
        continuation=offset+50 if len(rows)>50 else None
        visible=[]
        for row in rows[:50]:
            try:
                with db.transaction():
                    grant(user, row['kind'])
                    from .code_app_access import REVISION,source_access
                    if REVISION in user:
                        if row['kind']=='url':db.execute('SELECT lumen_lock_code_area(%s,%s)',(user['device_id'],'projects'))
                        else:source_access(db,user,[],[dict(kind=row['kind'],id=str(row['id']),revision=row['revision'])])
            except HTTPException:
                continue
            try:
                with db.transaction():
                    meta=source_metadata(db,dict(kind=row['kind'],id=str(row['id']),revision=row['revision'])) if row['kind']!='url' else {'supported':True}
                    row['eligible'] = meta['supported']
            except HTTPException:
                row['eligible'] = False
            visible.append(row)
        return dict(items=visible,next_offset=continuation)
    else:raise HTTPException(422, 'Unbekannte Inhaltsauswahl.')
    return dict(items=rows[:50], next_offset=offset+50 if len(rows)>50 else None)


def reference(db, user, ref, project_id, destination):
    from .project_collections import file_link_anchor
    kind = ref['kind']; identity = UUID(ref['id']);grant(user, kind)
    if project_id:
        linked = file_link_anchor(db,UUID(project_id),identity,historical=True) if kind=='file' else db.execute(
            'SELECT 1 FROM project_collection_links WHERE project_id=%s AND kind=%s AND resource_id=%s',
            (UUID(project_id),kind,identity)).fetchone()
        if not linked:raise HTTPException(403, 'Diese Quelle gehört nicht mehr zum gewählten Projekt.')
    if kind == 'url':
        row=db.execute('SELECT id,title,url,revision,data_owner,updated FROM project_web_links WHERE id=%s',(identity,)).fetchone()
        if not row:raise HTTPException(404, 'Die Webadresse ist nicht mehr freigegeben.')
        ensure_audience(db,[row['data_owner']],destination)
        return dict(id=str(identity),kind=kind,title=row['title'],revision=row['revision'],url=row['url'],updated=row['updated'])
    row=db.execute("SELECT id,revision,updated FROM documents WHERE id=%s AND kind='note' AND NOT deleted",(identity,)).fetchone() if kind=='note' else db.execute("""SELECT f.id,f.version AS revision,f.updated FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner
      WHERE a.id=%s AND a.purpose='user' AND NOT a.trashed AND f.purpose='user' AND f.current AND NOT f.trashed""",(identity,)).fetchone()
    if not row:raise HTTPException(404, 'Die ausgewählte Quelle ist nicht mehr freigegeben.')
    value=dict(id=str(row['id']),kind=kind,revision=row['revision'],mode='reference')
    from .code_app_access import REVISION,source_access
    if REVISION in user:source_access(db,user,[],[value])
    meta=read(db,value,metadata_only=True,destination=destination)
    return {**value,'title':meta['title'],'updated':row['updated']}


def resolve(db, blocks, user, *, since=None, until=None, metadata_only=False, destination=None, zone='Europe/Zurich'):
    validate(blocks)
    until = until or datetime.now(timezone.utc)
    if isinstance(until,str):until=datetime.fromisoformat(until)
    if isinstance(since,str):since=datetime.fromisoformat(since)
    from .code_app_access import REVISION
    projects={}
    for identity in project_ids(blocks):
        grant(user,'project_task')
        if REVISION in user:db.execute('SELECT lumen_lock_code_area(%s,%s)',(user['device_id'],'projects'))
        current=project(db,UUID(identity))
        if current['archived']:raise HTTPException(409,'Das Quellprojekt ist archiviert.')
        projects[identity]=dict(title=current['title'],revision=current['revision'])
    groups=[];refs=[];texts=[]
    def add_ref(ref, project_id, changed=False):
        item=reference(db,user,ref,project_id,destination)
        if changed and (item['updated']>until or since and item['updated']<=since):return None
        refs.append(item)
        if not metadata_only:
            value={'text':'Gespeicherte Webadresse (Seiteninhalt nicht abgerufen):\n'+item['url']} if item['kind']=='url' else read(db,item,destination=destination)
            if value.get('truncated') or value.get('next_offset') is not None:raise HTTPException(413,'Die Quelle ist zu groß für einen einzelnen Automation-Kontext. Bitte einen kleineren Inhalt auswählen.')
            text=value['text']
            texts.append(item['title']+'\n'+text)
        return item
    for block in blocks:
        kind=block['kind'];pid=block.get('project_id');items=[]
        if kind=='text':
            items=[dict(kind='text',text=block['text'])]
            if not metadata_only:texts.append(block['text'])
        if kind=='inbox_tasks':
            rows=inbox_tasks(db,user)
            if len(rows)>500:raise HTTPException(413,'Höchstens 500 persönliche Aufgaben auswählen.')
            selected=set(block.get('ids',[]))
            if block['scope']=='selected' and not selected <= {str(r['id']) for r in rows}:raise HTTPException(403,'Eine ausgewählte Inbox-Aufgabe ist nicht mehr verfügbar.')
            today=until.astimezone(ZoneInfo(zone)).date()
            chosen=[r for r in rows if r['state']!='completed' and (block['scope']=='open' or block['scope']=='selected' and str(r['id']) in selected or block['scope']=='due' and r['due'] is not None and r['due']<=today+timedelta(days=7))]
            for row in chosen:
                item=dict(kind='inbox_task',id=str(row['id']),title=row['title'],revision=row['revision'],state=row['state'],updated=row['updated'].isoformat(),due=str(row['due']) if row['due'] else None)
                items.append(item)
                if not metadata_only and len(chosen)<=20:texts.append(json.dumps(item,ensure_ascii=False))
            if not metadata_only and len(chosen)>20:texts.append(json.dumps(dict(kind='inbox_tasks',count=len(chosen),on=today.isoformat(),status='upcoming' if block['scope']=='due' else 'open',instruction='Read the live list with lumen_inbox_tasks and follow next. Read individual content only when needed.'),ensure_ascii=False))
        if kind in ('tasks','changes'):
            rows=tasks(db,user,pid)
            if len(rows)>1000:raise HTTPException(413,'Zu viele Aufgaben. Bitte ein Projekt oder einzelne Aufgaben auswählen.')
            chosen=[r for r in rows if (kind=='changes' and r['updated']<=until and (since is None or r['updated']>since)) or kind=='tasks' and matches_task(r,block['scope'],block.get('ids',[]),today=until.astimezone(ZoneInfo(zone)).date())]
            if kind=='tasks' and block['scope']=='selected' and {str(r['id']) for r in chosen}!=set(block.get('ids',[])):raise HTTPException(403,'Eine ausgewählte Aufgabe ist nicht mehr freigegeben oder gehört nicht zum Projekt.')
            for row in chosen:
                item=dict(kind='task',id=str(row['id']),project_id=str(row['project_id']),title=row['title'],revision=row['revision'],state=row['state'],updated=row['updated'].isoformat(),due=str(row['due']) if row['due'] else None)
                items.append(item)
                if not metadata_only:texts.append(row['title']+'\nStatus: '+row['state']+'\nFrist: '+(str(row['due']) if row['due'] else 'keine')+'\n'+row['notes']+'\n'+row['goal'])
        if kind in ('conversations','changes'):
            ids=block.get('ids',[])
            if kind=='changes':
                page=catalog(db,user,'conversations',pid)
                if page['next_offset'] is not None:raise HTTPException(413,'Bitte die Gesprächsauswahl weiter eingrenzen.')
                ids=[str(x['id']) for x in page['items']]
            grant(user,'conversation')
            for identity in ids:
                if pid and not db.execute("SELECT 1 FROM project_collection_links WHERE project_id=%s AND kind='conversation' AND resource_id=%s",(UUID(pid),UUID(identity))).fetchone():raise HTTPException(403,'Dieses Gespräch gehört nicht mehr zum gewählten Projekt.')
                rows=db.execute("""SELECT id,title,context_revision,created FROM tasks WHERE conversation_id=%s
                  AND kind='assistant' AND state='completed' AND NOT dismissed AND updated<=%s
                  AND (%s::timestamptz IS NULL OR updated>%s) ORDER BY created,id LIMIT 51""",
                  (UUID(identity),until,since if kind=='changes' or block['scope']=='new' else None,since if kind=='changes' or block['scope']=='new' else None)).fetchall()
                if len(rows)>50:raise HTTPException(413,'Mehr als fünfzig Gesprächsbeiträge. Bitte neue Beiträge statt des ganzen Verlaufs wählen.')
                if not rows and not db.execute("SELECT 1 FROM tasks WHERE conversation_id=%s AND kind='assistant' AND state='completed' AND NOT dismissed LIMIT 1",(UUID(identity),)).fetchone():raise HTTPException(403,'Das ausgewählte Gespräch ist nicht mehr freigegeben.')
                for row in rows:
                    ref=dict(kind='conversation',id=str(row['id']),revision=row['context_revision'],mode='reference')
                    from .code_app_access import source_access
                    if REVISION in user:source_access(db,user,[],[ref])
                    value=read(db,ref,metadata_only=metadata_only,destination=destination)
                    item={**ref,'title':row['title'],'conversation_id':identity};items.append(item);refs.append(item)
                    if not metadata_only:texts.append(value['title']+'\n'+value['text'])
        if kind in ('sources','changes'):
            selected=block.get('refs',[])
            if kind=='changes':
                page=catalog(db,user,'sources',pid)
                if page['next_offset'] is not None:raise HTTPException(413,'Bitte die Quellenauswahl weiter eingrenzen.')
                selected=[dict(id=str(x['id']),kind=x['kind']) for x in page['items'] if x['eligible']]
            for ref in selected:
                item=add_ref(ref,pid,kind=='changes')
                if item:items.append(item)
        if len(items)>(500 if kind=='inbox_tasks' else 50):raise HTTPException(413,'Mehr als fünfzig Inhalte in einem Baustein. Bitte die Auswahl eingrenzen.')
        for identity in sorted({x['project_id'] for x in items if x.get('project_id')} - projects.keys()):
            current=project(db,UUID(identity))
            projects[identity]=dict(title=current['title'],revision=current['revision'])
        groups.append(dict(kind=kind,project_id=pid,items=items))
    text='\n\n---\n\n'.join(texts)
    if len(text)>120000:raise HTTPException(413,'Die Auswahl überschreitet 120.000 Zeichen. Bitte weniger Inhalte auswählen.')
    result=dict(text=text,groups=groups,refs=refs,projects=projects,signature=signature(dict(groups=groups,projects=projects)),since=since.isoformat() if since else None,until=until.isoformat(),zone=zone)
    return json.loads(json.dumps(result,default=str))


def baseline(db, entry_id, revision):
    row=db.execute("""SELECT value->'contents'->>'until' AS until FROM code_block_runs
      WHERE entry_id=%s AND entry_revision=%s AND state='completed' AND NOT testing
      AND value->'contents'->>'until' IS NOT NULL ORDER BY created DESC,id DESC LIMIT 1""",(entry_id,revision)).fetchone()
    return row['until'] if row else None


def authorize_snapshot(db, contents, user):
    """Recheck current access to cached sources without expanding the saved selection."""
    from .code_app_access import REVISION,source_access
    for identity in contents['projects']:
        grant(user,'project_task')
        if REVISION in user:db.execute('SELECT lumen_lock_code_area(%s,%s)',(user['device_id'],'projects'))
        project(db,UUID(identity))
    for group in contents['groups']:
        if group['kind']=='inbox_tasks':
            from .inbox import task_lock
            task_lock(db,user)
            ids={UUID(row['id']) for row in group['items']}
            available={r['id'] for r in db.execute("SELECT id FROM inbox_tasks WHERE id=ANY(%s::uuid[]) AND state='ready' AND NOT trashed AND NOT done",(list(ids),)).fetchall()}
            if available!=ids:raise HTTPException(409,'Eine verwendete Aufgabe ist erledigt oder nicht mehr verfügbar.')
            continue
        pid=group.get('project_id')
        for item in group['items']:
            kind=item['kind']
            if kind=='task':
                if not db.execute('SELECT 1 FROM project_items WHERE id=%s AND project_id=%s AND NOT archived',(UUID(item['id']),UUID(item['project_id']))).fetchone():raise HTTPException(403,'Eine Aufgabenquelle ist nicht mehr freigegeben.')
            elif kind=='conversation':
                grant(user,'conversation')
                row=db.execute("SELECT context_revision FROM tasks WHERE id=%s AND state='completed' AND NOT dismissed",(UUID(item['id']),)).fetchone()
                if not row:raise HTTPException(403,'Eine Gesprächsquelle ist nicht mehr freigegeben.')
                if pid and not db.execute("SELECT 1 FROM project_collection_links WHERE project_id=%s AND kind='conversation' AND resource_id=%s",(UUID(pid),UUID(item['conversation_id']))).fetchone():raise HTTPException(403,'Das Gespräch gehört nicht mehr zum Quellprojekt.')
                ref={**item,'revision':row['context_revision']}
                if REVISION in user:source_access(db,user,[],[ref])
                read(db,ref,metadata_only=True)
            elif kind in ('note','file','url'):
                reference(db,user,item,pid,None)
