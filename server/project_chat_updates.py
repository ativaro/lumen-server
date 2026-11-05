"""New project file versions are proposed from metadata and acknowledged per conversation."""
from fastapi import HTTPException
from .context import FOLDER_TREE, file_audience_storages
from .project_collections import grant, mobile_file_areas, project_folders
from .resource_text import capability


def read_versions(db, conversation_id, actor_id):
    rows = db.execute("""SELECT DISTINCT c.arguments->>'id' AS id, c.arguments->>'revision' AS revision
        FROM tasks t JOIN assistant_tool_calls c ON c.task_id=t.id
        WHERE t.conversation_id=%s AND t.actor_id=%s AND c.state='completed'
        AND (c.name='lumen_project_source_describe' OR
            (c.name='lumen_project_source_read' AND c.arguments->>'kind'='file'
             AND c.result->>'content_status' IS DISTINCT FROM 'metadata_only'
             AND (coalesce(c.result->>'text','')<>'' OR c.result ? '_image')))""",
        (conversation_id, actor_id)).fetchall()
    return {(r['id'], int(r['revision'])) for r in rows if r['revision']}


def files_since_start(db, task, project_id, user):
    """Read only current, audience-eligible project files; no extraction or model invocation."""
    root = db.execute("""SELECT p.sources,p.selected,p.initial_files,t.created FROM project_chat_contexts p
        JOIN tasks t ON t.id=p.task_id WHERE t.id=%s AND t.actor_id=%s AND p.project_id=%s""",
        (task['conversation_id'], user['id'], project_id)).fetchone()
    if not root:
        return []
    if user.get('device_kind') == 'mobile':
        areas = mobile_file_areas(db, user)
        if not areas:
            return []
    else:
        try:
            grant(user, 'file')
        except HTTPException as error:
            if error.status_code != 403:
                raise
            return []
        areas = {'photos', 'drive'}
    audience = file_audience_storages(db, task['data_owner'])
    baseline = root['initial_files']
    if baseline is None:
        baseline = {s['id']: s['revision'] for s in root['sources'] if s['kind']=='file' and s['eligible']}
    # Older explicit selections have no full initial inventory. Only propose provable later additions.
    historical_selection = root['selected'] and root['initial_files'] is None
    folders = project_folders(db, project_id)
    later_folder_files = set()
    if historical_selection and folders:
        later = db.execute("SELECT resource_id FROM project_collection_links WHERE project_id=%s AND kind='folder' AND created>%s",
                           (project_id,root['created'])).fetchall()
        if later:
            later_folder_files = {r['id'] for r in db.execute(FOLDER_TREE + '''
                SELECT f.id FROM files f JOIN source_folders d ON f.folder_id=d.id AND f.data_owner=d.data_owner
                WHERE f.current AND NOT f.trashed AND f.purpose='user' LIMIT 5001''',
                ([r['resource_id'] for r in later],)).fetchall()}
    rows = db.execute(FOLDER_TREE + """
        , members AS (
           SELECT f.id, l.created AS joined FROM project_collection_links l JOIN files a ON a.id=l.resource_id
           JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner
           WHERE l.project_id=%s AND l.kind='file' AND a.purpose='user' AND NOT a.trashed
           UNION ALL SELECT f.id, NULL FROM files f JOIN source_folders d ON d.id=f.folder_id AND d.data_owner=f.data_owner
        )
        SELECT f.id,f.name,f.version,f.mime,f.size,f.created,max(m.joined) AS joined,c.choice
        FROM members m JOIN files f ON f.id=m.id LEFT JOIN project_chat_file_choices c
          ON c.conversation_id=%s AND c.actor_id=%s AND c.file_id=f.id AND c.revision=f.version
        WHERE f.current AND NOT f.trashed AND f.purpose='user'
          AND (%s OR f.data_owner=ANY(%s::lumen_data_owner[]))
          AND (%s OR CASE WHEN lumen_photo_contains(f.data_owner,f.folder_id) THEN %s ELSE %s END)
        GROUP BY f.id,c.choice ORDER BY f.name,f.id LIMIT 5001""",
        (folders, project_id, task['conversation_id'], user['id'], audience is None, audience or [],
         len(areas)==2, 'photos' in areas, 'drive' in areas)).fetchall()
    if len(rows)>5000:
        raise HTTPException(413,'Maximal 5.000 Projektdateien pro Gespräch.')
    read = None
    result = []
    for row in rows:
        identity = str(row['id'])
        if baseline.get(identity)==row['version'] or not capability(row)['inspectable']:
            continue
        if historical_selection and row['id'] not in later_folder_files and max(row['created'], row['joined'] or row['created']) <= root['created']:
            continue
        if read is None:
            read = read_versions(db, task['conversation_id'], user['id'])
        result.append(dict(id=identity, kind='file', revision=row['version'], title=row['name'],
                           choice=row['choice'], read=(identity,row['version']) in read))
    return result


def pending(files):
    return [f for f in files if not f['read'] and f['choice'] not in ('skip','include')]


def decide(db, task, user, refs, choice):
    db.cursor().executemany("""INSERT INTO project_chat_file_choices(conversation_id,actor_id,file_id,revision,choice)
        VALUES(%s,%s,%s,%s,%s) ON CONFLICT(conversation_id,actor_id,file_id,revision)
        DO UPDATE SET choice=excluded.choice""",
        [(task['conversation_id'],user['id'],ref['id'],ref['revision'],choice) for ref in refs])
