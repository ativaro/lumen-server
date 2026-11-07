"""Native project lists retain the existing paging and independent membership boundary."""
from uuid import uuid4

from server.db import connection
from test_auth import account
from test_project_sync import paired
from test_desktop_app_scopes import grant_all, app_client
from test_rust_api import rust_server as rust_server, auth


def seed(user, count=1):
    with connection() as db:
        return [str(db.execute("INSERT INTO project_collections(id,owner_id,title,notes,created,updated) VALUES(%s,%s,%s,%s,now()+%s*interval '1 second',now()+%s*interval '1 second') RETURNING id", (uuid4(),user['id'],f'Projekt {i:03d}',f'Literal_% {i}',i,i)).fetchone()['id']) for i in range(count)]


def test_project_lists_page_and_filter_like_existing_clients(rust_server):
    owner,user=account()
    projects=seed(user,105)
    with connection() as db:
        db.execute("UPDATE project_collections SET created=date_trunc('second',created)+interval '0.1234 second',updated=date_trunc('second',updated)+interval '0.1234 second' WHERE owner_id=%s", (user['id'],))
    native,device=paired(owner,['projects'])
    for path,client,headers in [('/api/project-collections',owner,auth(owner)),('/bridge/project-collections',native,dict(Authorization=native.headers['Authorization'])),('/bridge/projects',native,dict(Authorization=native.headers['Authorization']))]:
        for params in ({},{'offset':50},{'offset':100},{'query':'Literal_% 10'},{'offset':5000},{'offset':'1.0'},{'offset':' 01 '},{'offset':'1_0'}):
            expected=client.get(path,params=params)
            result=rust_server.get(path,params=params,headers=headers)
            assert result.status_code==expected.status_code==200
            assert result.json()==expected.json()
        for params in ({'offset':-1},{'offset':5001},{'offset':'1__0'},{'offset':'1.01'}):
            assert rust_server.get(path,params=params,headers=headers).status_code==422
    reader,person=account()
    with connection() as db:
        db.execute("INSERT INTO project_collection_members(project_id,user_id,role) VALUES(%s,%s,'reader')",(projects[0],person['id']))
    visible=rust_server.get('/api/project-collections',headers=auth(reader)).json()
    assert len(visible['items'])==1 and visible['items'][0]['role']=='reader'
    assert visible['items'][0]['id']==projects[0] and 'notes' not in visible['items'][0]
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(projects[0],person['id']))
    assert rust_server.get('/api/project-collections',headers=auth(reader)).json()['items']==[]
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s",(device['id'],))
    assert rust_server.get('/bridge/project-collections',headers={'Authorization':native.headers['Authorization']}).status_code==401


def test_project_list_requires_its_current_desktop_scope(rust_server):
    owner,user,device,native=grant_all()
    seed(user)
    projects=app_client(native,user,device,'projects')
    notes=app_client(native,user,device,'notes')
    assert rust_server.get('/api/project-collections',headers=auth(projects)).json()==projects.get('/api/project-collections').json()
    assert rust_server.get('/api/project-collections',headers=auth(notes)).status_code==403
    access='/api/devices/'+device['id']+'/data-access'
    current=owner.get(access).json()
    owner.put(access,json={'areas':['notes'],'revision':current['revision']}).raise_for_status()
    assert rust_server.get('/api/project-collections',headers=auth(projects)).status_code==403


def test_project_create_replay_collision_and_validation(rust_server):
    from concurrent.futures import ThreadPoolExecutor
    owner, _ = account()
    other, _ = account()
    native, _ = paired(owner, ['projects'])
    for path, headers in [('/api/project-collections', auth(owner)), ('/bridge/project-collections', dict(native.headers))]:
        identity = str(uuid4())
        body = {'id': identity, 'title': '  Projekt 漢字  ', 'notes': 'A genuine project, with its own sources.'}
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: rust_server.post(path, headers=headers, json=body), range(8)))
        assert [x.status_code for x in results] == [200]*8, [x.text for x in results]
        assert all(x.json() == results[0].json() for x in results)
        project = results[0].json()
        assert project == owner.get('/api/project-collections/'+identity).json()['project']
        assert project['title'] == 'Projekt 漢字' and project['revision'] == 1 and project['role'] == 'manager'
        assert rust_server.post(path, headers=headers, json={**body, 'notes': 'changed'}).status_code == 409
        assert rust_server.post('/api/project-collections', headers=auth(other), json=body).status_code == 409
        with connection() as db:
            db.execute('UPDATE project_collections SET archived=true WHERE id=%s', (identity,))
        assert rust_server.post(path, headers=headers, json=body).json()['archived'] is True
        for bad in ({'title': ''}, {'title': ' '}, {'title': 'x'*161}, {'title': 1}, {'notes': None}, {'notes': 'x'*12001}, {'id': 'invalid'}, {'owner_id': str(uuid4())}, {'workspace_id': str(uuid4())}):
            payload = {**body, 'id': str(uuid4()), **bad}
            expected = owner.post('/api/project-collections', json=payload)
            result = rust_server.post(path, headers=headers, json=payload)
            assert result.status_code == expected.status_code == 422, (bad, result.text)
    bad_csrf = {**auth(owner), 'X-Lumen-CSRF': 'wrong'}
    assert rust_server.post('/api/project-collections', headers=bad_csrf, json={'id':str(uuid4()),'title':'Denied'}).status_code == 403
    denied, _ = paired(owner, ['notes'])
    assert rust_server.post('/bridge/project-collections', headers=dict(denied.headers), json={'id':str(uuid4()),'title':'Denied'}).status_code == 403
    for path in ('/api/project-collections', '/bridge/project-collections', '/bridge/projects'):
        assert rust_server.head(path, headers=auth(owner)).status_code == 405


def test_project_sources_are_batched_metadata_and_keep_independent_access(rust_server, monkeypatch, tmp_path):
    from server.files import immutable_file
    from test_account_sync import share
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    reader, person = account()
    outsider, _ = account()
    project = owner.post('/api/project-collections', json={'id':str(uuid4()),'title':'Source references'}).json()
    shared = share(user, person, 'reader')
    # Seed both owners directly; regular creation never accepts caller-chosen ownership.
    with connection() as db:
        db.execute("INSERT INTO project_collection_members(project_id,user_id,role) VALUES(%s,%s,'reader')", (project['id'],person['id']))
        for i in range(55):
            identity = uuid4()
            destination = user['data_owner'] if i%2 else shared
            db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note',%s,'Never include bodies in metadata')", (identity,destination,user['id'],'Source '+str(i)))
            db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id,created) VALUES(%s,'note',%s,now()+%s*interval '1 second')", (project['id'],identity,i))
    file = immutable_file(uuid4(), shared, user, 'Shared source.txt', b'Never include file content in metadata')
    with connection() as db:
        db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'file',%s)", (project['id'],file['id']))
    for client in (owner, reader):
        for offset in (0, 50, 5000):
            path = '/api/project-collections/'+project['id']
            expected = client.get(path, params={'offset':offset})
            result = rust_server.get(path, params={'offset':offset}, headers=auth(client))
            assert result.status_code == expected.status_code == 200, result.text
            assert result.json() == expected.json()
            assert 'Never include' not in result.text
    assert rust_server.get(path, headers=auth(outsider)).status_code == 404
    device, _ = paired(owner, ['projects'])
    path = '/bridge/project-collections/'+project['id']
    actual = rust_server.get(path, headers=dict(device.headers))
    assert actual.json() == device.get(path).json()
    assert not any(x['available'] for x in actual.json()['links'])
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,person['id']))
    path = '/api/project-collections/'+project['id']
    actual = rust_server.get(path, headers=auth(reader))
    assert actual.json() == reader.get(path).json()
    assert not any(x['available'] for x in actual.json()['links'])


def test_project_source_kinds_and_device_caps(rust_server):
    from test_projects import create as planned
    owner, user, device, native = grant_all()
    project = owner.post('/api/project-collections', json={'id':str(uuid4()),'title':'Typed sources'}).json()
    root = project['id']
    assert owner.get('/api/projects/'+root).status_code == 200
    parent = planned(owner, root, root, 'Section')
    item = planned(owner, root, parent['id'], 'To do', 'manual')
    note = owner.post('/api/documents', json={'title':'Note','body':'Private body'}).json()
    references = [('note', note['id']), ('project_task', item['id'])]
    with connection() as db:
        folder, url = uuid4(), uuid4()
        db.execute("INSERT INTO file_folders(id,data_owner,name) VALUES(%s,%s,'Folder')", (folder,user['data_owner']))
        db.execute("INSERT INTO project_web_links(id,data_owner,owner_id,title,url) VALUES(%s,%s,%s,'Link','https://example.org/source')", (url,user['data_owner'],user['id']))
        references += [('folder', folder), ('url', url)]
        for kind, resource_kind in [('manual','task'), ('assistant','conversation')]:
            identity = uuid4()
            db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,state,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,%s,'Fixture',%s,'completed',%s,'fixture',%s)", (identity,user['data_owner'],user['id'],'Typed '+kind,kind,str(identity),identity))
            references.append((resource_kind,identity))
        for kind, identity in references:
            db.execute('INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',(root,kind,identity))
    scoped = app_client(native,user,device,'projects')
    denied, _ = paired(owner, ['projects'])
    allowed, _ = paired(owner, ['projects','notes','drive','tasks'])
    for client, path, headers in [(owner,'/api/project-collections/'+root,auth(owner)), (scoped,'/api/project-collections/'+root,auth(scoped)), (denied,'/bridge/project-collections/'+root,dict(denied.headers)), (allowed,'/bridge/project-collections/'+root,dict(allowed.headers))]:
        expected = client.get(path)
        result = rust_server.get(path,headers=headers)
        assert result.status_code == expected.status_code == 200, result.text
        assert result.json() == expected.json()
        for kind in {r[0] for r in references}:
            search_path='/bridge/project-collections/resources/search' if path.startswith('/bridge/') else '/api/project-collections/resources/search'
            search=rust_server.get(search_path,headers=headers,params={'kind':kind})
            baseline=client.get(search_path,params={'kind':kind})
            assert search.status_code==baseline.status_code, search.text
            if search.status_code==200:
                assert search.json()==baseline.json()


def test_project_mobile_sources_follow_photos_and_drive_grants(rust_server, monkeypatch, tmp_path):
    from test_mobile_scopes import paired_mobile
    from server.files import immutable_file
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, mobile, device = paired_mobile()
    project = owner.post('/api/project-collections', json={'id':str(uuid4()),'title':'Mobile sources'}).json()
    folder = owner.post('/api/file-folders', json={'name':'Photos'}).json()
    owner.put('/api/photos/settings',json={'enabled':True,'folder_id':folder['id']}).raise_for_status()
    files = [immutable_file(uuid4(),user['data_owner'],user,name,b'Only metadata here') for name in ('Photo.txt','Drive.txt')]
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(folder['id'],files[0]['id']))
        for file in files:
            db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'file',%s)",(project['id'],file['id']))
        db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'folder',%s)",(project['id'],folder['id']))
    access = '/api/devices/'+device+'/data-access'
    path = '/api/project-collections/'+project['id']
    for area, visible in [('photos',2),('drive',1),('notes',0)]:
        current=owner.get(access).json()
        owner.put(access,json={'areas':['projects',area],'revision':current['revision']}).raise_for_status()
        actual=rust_server.get(path,headers=auth(mobile))
        expected=mobile.get(path)
        assert actual.status_code==expected.status_code==200, actual.text
        assert actual.json()==expected.json()
        assert sum(x['available'] for x in actual.json()['links'])==visible
        question_path='/api/project-collections/'+project['id']+'/question-sources'
        questions=rust_server.get(question_path,headers=auth(mobile))
        assert questions.json()==mobile.get(question_path).json()
        for kind in ('file','folder'):
            search_path='/api/project-collections/resources/search'
            search=rust_server.get(search_path,headers=auth(mobile),params={'kind':kind})
            baseline=mobile.get(search_path,params={'kind':kind})
            assert search.status_code==baseline.status_code,search.text
            if search.status_code==200:
                assert search.json()==baseline.json()


def test_project_create_competing_first_requests_stress(rust_server):
    from concurrent.futures import ThreadPoolExecutor
    owner, _ = account()
    headers = auth(owner)
    with ThreadPoolExecutor(max_workers=2) as pool:
        for i in range(20):
            body = {'id':str(uuid4()),'title':'Concurrent first create '+str(i)}
            responses = list(pool.map(lambda i: rust_server.post('/api/project-collections',headers=headers,json=body) if i == 0 else owner.post('/api/project-collections',json=body),range(2)))
            assert all(r.status_code==200 for r in responses), [r.text for r in responses]
            assert responses[0].json()==responses[1].json()


def test_project_link_cas_does_not_copy_or_grant_sources(rust_server, monkeypatch, tmp_path):
    from server.files import immutable_file
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner, user = account()
    reader, person = account()
    native, _ = paired(owner,['projects','drive','notes'])
    denied, _ = paired(owner,['projects'])
    project = owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Materials'}).json()
    note = owner.post('/api/documents',json={'title':'Original','body':'Unchanged'}).json()
    file = immutable_file(uuid4(),user['data_owner'],user,'source.txt',b'Immutable content')
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project['id'],person['id']))
    path='/api/project-collections/'+project['id']+'/links'
    body={'revision':1,'kind':'note','resource_id':note['id']}
    assert rust_server.post(path,headers=auth(reader),json=body).status_code in (403,404)
    assert rust_server.post(path.replace('/api/','/bridge/'),headers=dict(denied.headers),json=body).status_code==403
    linked=rust_server.post(path,headers=auth(owner),json=body)
    assert linked.status_code==200,linked.text
    assert linked.json()['revision']==2
    assert rust_server.post(path,headers=auth(owner),json=body).status_code==409
    assert rust_server.post(path,headers=auth(owner),json={**body,'revision':2,'resource_id':str(uuid4())}).status_code==404
    paired_path=path.replace('/api/','/bridge/')
    second=rust_server.post(paired_path,headers=dict(native.headers),json={'revision':'2','kind':'file','resource_id':str(file['id'])})
    assert second.status_code==200,second.text
    assert second.json()['revision']==3
    assert owner.get('/api/project-collections/'+project['id']).json()['project']==second.json()
    assert all(not x['available'] for x in reader.get('/api/project-collections/'+project['id']).json()['links'])
    removed=rust_server.request('DELETE',paired_path,headers=dict(native.headers),json={**body,'revision':3})
    assert removed.status_code==200 and removed.json()['revision']==4,removed.text
    assert owner.get('/api/documents/'+note['id']).json()['body']=='Unchanged'
    assert owner.get('/api/project-collections/'+project['id']).json()['links'][0]['kind']=='file'
    for bad in ({'kind':'bad'},{'revision':0},{'resource_id':'bad'},{'owner_id':str(uuid4())}):
        assert rust_server.post(path,headers=auth(owner),json={**body,'revision':4,**bad}).status_code==422
    with connection() as db:
        db.execute('UPDATE project_collections SET archived=true WHERE id=%s',(project['id'],))
    assert rust_server.request('DELETE',path,headers=auth(owner),json={**body,'revision':4}).status_code==409


def test_project_paired_creation_and_disconnected_write(rust_server):
    import json
    import socket
    import time
    owner, user = account()
    native, _ = paired(owner, ['projects'])
    identity = str(uuid4())
    path = '/bridge/projects/'+identity
    body = {'title':'Paired project','notes':'Legacy title-only request ignores this field'}
    first = rust_server.post(path,headers=dict(native.headers),json=body)
    assert first.status_code==200,first.text
    assert first.json()==native.post(path,json=body).json()
    assert first.json()['notes']==''
    new_id=str(uuid4())
    payload=json.dumps({'id':new_id,'title':'Finish after disconnect'}).encode()
    headers=auth(owner)
    wire=('POST /api/project-collections HTTP/1.1\r\nHost: testserver\r\n'+''.join(k+': '+v+'\r\n' for k,v in headers.items())+'Content-Type: application/json\r\nContent-Length: '+str(len(payload))+'\r\n\r\n').encode()+payload
    with connection() as held:
        held.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Finish after disconnect')", (new_id,user['id']))
        with socket.create_connection((rust_server.base_url.host,rust_server.base_url.port),timeout=3) as sock:
            sock.sendall(wire)
            deadline=time.monotonic()+3
            while True:
                with connection() as monitor:
                    waiting=monitor.execute("SELECT count(*) AS n FROM pg_stat_activity WHERE datname=current_database() AND wait_event_type='Lock' AND query LIKE 'INSERT INTO project_collections%' AND pid<>pg_backend_pid()").fetchone()['n']
                if waiting:
                    break
                assert time.monotonic()<deadline, 'Native write never passed admission'
                time.sleep(.01)
        held.rollback()
    deadline=time.monotonic()+3
    while True:
        existing=owner.get('/api/project-collections/'+new_id)
        if existing.status_code==200:
            break
        assert time.monotonic()<deadline, 'Admitted write was lost after disconnect'
        time.sleep(.02)
    retry=rust_server.post('/api/project-collections',headers=headers,json={'id':new_id,'title':'Finish after disconnect'})
    assert retry.status_code==200,retry.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM project_collections WHERE id=%s',(new_id,)).fetchone()['n']==1


def test_project_edit_preserves_running_work_and_pauses_attached_routines(rust_server):
    from test_projects import create as planned
    owner, user = account()
    project = owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Before'}).json()
    root = project['id']
    parent = planned(owner,root,root,'Section')
    child = planned(owner,root,parent['id'],'Work','analysis')
    routine, task = uuid4(),uuid4()
    with connection() as db:
        db.execute("INSERT INTO routines(id,data_owner,user_id,name,kind,prompt,trigger,interval_minutes,cron,timezone,project_id,project_item_id,enabled) VALUES(%s,%s,%s,'Attached','assistant','Test','interval',60,'0 9 * * *','Europe/Zurich',%s,%s,true)",(routine,user['data_owner'],user['id'],root,child['id']))
        db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,state,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,'Running','Fixture','assistant','running',%s,'fixture',%s)",(task,user['data_owner'],user['id'],str(task),task))
        db.execute("INSERT INTO project_runs(task_id,project_id,item_id,request_id,snapshot) VALUES(%s,%s,%s,%s,'{}')",(task,root,child['id'],uuid4()))
    path='/api/project-collections/'+root
    project=owner.get(path).json()['project']
    body={'revision':project['revision'],'title':'After','notes':'Updated','archived':True}
    blocked=rust_server.put(path,headers=auth(owner),json=body)
    assert blocked.status_code==409 and 'läuft noch' in blocked.json()['detail'],blocked.text
    assert owner.get(path).json()['project']==project
    with connection() as db:
        assert db.execute('SELECT enabled FROM routines WHERE id=%s',(routine,)).fetchone()['enabled']
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task,))
    result=rust_server.put(path,headers=auth(owner),json=body)
    assert result.status_code==200,result.text
    assert result.json()==owner.get(path).json()['project']
    with connection() as db:
        item=db.execute('SELECT title,notes,archived FROM project_items WHERE id=%s',(root,)).fetchone()
        assert item=={'title':'After','notes':'Updated','archived':True}
        assert not db.execute('SELECT enabled FROM routines WHERE id=%s',(routine,)).fetchone()['enabled']
        assert db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s AND kind='project.changed' AND payload->>'id'=%s",(root,root)).fetchone()['n']>=1
    conflict=rust_server.put(path,headers=auth(owner),json=body)
    assert conflict.status_code==409


def test_project_members_are_scoped_and_changes_require_current_manager(rust_server):
    owner,user=account()
    reader,person=account()
    outsider,_=account()
    project=owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Members'}).json()
    path='/api/project-collections/'+project['id']+'/members'
    loaded=rust_server.get(path,headers=auth(owner))
    assert loaded.status_code==200,loaded.text
    assert loaded.json()==owner.get(path).json()
    body={'revision':1,'email':person['email'].upper(),'role':'reader'}
    added=rust_server.put(path,headers=auth(owner),json=body)
    assert added.status_code==200,added.text
    assert added.json()==owner.get(path).json()
    assert rust_server.get(path,headers=auth(reader)).json()==reader.get(path).json()
    hidden=rust_server.get(path,headers=auth(outsider))
    assert hidden.status_code==404
    denied=rust_server.put(path,headers=auth(reader),json={**body,'revision':2,'email':user['email']})
    assert denied.status_code in (403,404)
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='editor' WHERE project_id=%s AND user_id=%s",(project['id'],person['id']))
    denied=rust_server.put(path,headers=auth(reader),json={**body,'revision':2,'email':user['email']})
    assert denied.status_code==403
    protected=rust_server.request('DELETE',path+'/'+str(user['id']),headers=auth(owner),params={'revision':2})
    assert protected.status_code==409
    stale=rust_server.put(path,headers=auth(owner),json=body)
    assert stale.status_code==409
    removed=rust_server.request('DELETE',path+'/'+str(person['id']),headers=auth(owner),params={'revision':2})
    assert removed.status_code==200 and removed.json()=={'removed':True},removed.text
    revoked=rust_server.get(path,headers=auth(reader))
    assert revoked.status_code==404
    assert len(owner.get(path).json()['items'])==1


def test_project_resource_picker_keeps_literal_search_and_grants(rust_server):
    owner,user=account()
    outsider,_=account()
    native,_=paired(owner,['projects','notes'])
    with connection() as db:
        for i in range(55):
            db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note',%s,'private')",(uuid4(),user['data_owner'],user['id'],'Literal %_ 漢字 '+str(i)))
    for path,client,headers in [('/api/project-collections/resources/search',owner,auth(owner)),('/bridge/project-collections/resources/search',native,dict(native.headers))]:
        for params in ({'kind':'note'},{'kind':'note','offset':50},{'kind':'note','query':'%_ 漢字'},{'kind':'note','query':"' OR 1=1 --"},{'kind':'task','category':'results'}):
            expected=client.get(path,params=params)
            actual=rust_server.get(path,params=params,headers=headers)
            assert actual.status_code==expected.status_code, actual.text
            if actual.status_code==200:
                assert actual.json()==expected.json()
    hidden=rust_server.get('/api/project-collections/resources/search',params={'kind':'note'},headers=auth(outsider))
    assert hidden.json()['items']==[]
    for params in ({'kind':'bad'},{'kind':'note','category':'results'},{'kind':'note','offset':5001},{'kind':'note','query':'x'*201}):
        actual=rust_server.get('/api/project-collections/resources/search',params=params,headers=auth(owner))
        assert actual.status_code==422


def test_project_question_source_picker_folders_and_ai_permission(rust_server,monkeypatch,tmp_path):
    from server.files import immutable_file
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account()
    reader,person=account()
    project=owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Question sources'}).json()
    root='/api/project-collections/'+project['id']
    folder=owner.post('/api/file-folders',json={'name':'Sources'}).json()
    file=immutable_file(uuid4(),user['data_owner'],user,'voice.wav',b'Content is not read by this picker','audio/wav')
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(folder['id'],file['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project['id'],person['id']))
    owner.post(root+'/links',json={'revision':1,'kind':'folder','resource_id':folder['id']}).raise_for_status()
    note=owner.post('/api/documents',json={'title':'Allowed note','body':'Do not include body','ai_allowed':True}).json()
    blocked=owner.post('/api/documents',json={'title':'Blocked note','body':'Do not include body','ai_allowed':False}).json()
    for source in (note,blocked):
        revision=owner.get(root).json()['project']['revision']
        owner.post(root+'/links',json={'revision':revision,'kind':'note','resource_id':source['id']}).raise_for_status()
    for client in (owner,reader):
        actual=rust_server.get(root+'/question-sources',headers=auth(client))
        assert actual.status_code==200,actual.text
        assert actual.json()==client.get(root+'/question-sources').json()
        assert 'Do not include body' not in actual.text
    selected=rust_server.get(root+'/question-sources',headers=auth(owner)).json()['items']
    assert next(x for x in selected if x['id']==str(file['id']))['eligible']
    assert not next(x for x in selected if x['id']==blocked['id'])['eligible']

    revision=owner.get(root).json()['project']['revision']
    owner.post(root+'/links',json={'revision':revision,'kind':'file','resource_id':str(file['id'])}).raise_for_status()
    replaced=owner.post('/api/files',data={'replaces':str(file['id']),'folder':folder['id']},files={'file':('voice.wav',b'New current bytes','audio/wav')})
    assert replaced.status_code==200,replaced.text
    current=replaced.json()
    questions=rust_server.get(root+'/question-sources',headers=auth(owner))
    assert questions.json()==owner.get(root+'/question-sources').json()
    current_files=[r for r in questions.json()['items'] if r['kind']=='file']
    assert len(current_files)==1 and current_files[0]['id']==current['id'] and current_files[0]['revision']==current['version']


def test_project_web_links_are_persisted_without_fetching_or_sharing(rust_server):
    owner,user=account()
    reader,person=account()
    project=owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Links'}).json()
    path='/api/project-collections/'+project['id']+'/web-links'
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project['id'],person['id']))
    body={'id':str(uuid4()),'revision':1,'title':'  Reference  ','url':'HTTP://unreachable.test.invalid/Source?q=1#part'}
    added=rust_server.post(path,headers=auth(owner),json=body)
    assert added.status_code==200,added.text
    assert added.json()['revision']==2
    again=rust_server.post(path,headers=auth(owner),json=body)
    assert again.json()==added.json()
    with connection() as db:
        row=db.execute('SELECT title,url FROM project_web_links WHERE id=%s',(body['id'],)).fetchone()
        assert row=={'title':'Reference','url':'http://unreachable.test.invalid/Source?q=1#part'}
    visible=reader.get('/api/project-collections/'+project['id']).json()['links']
    assert visible[0]['resource'] is None
    for url in ('file:///etc/passwd','javascript:alert(1)','https://name:password@example.test/','https://@example.test/','https://example.test/\nX','https://example.test:70000/'):
        result=rust_server.post(path,headers=auth(owner),json={**body,'id':str(uuid4()),'revision':2,'url':url})
        assert result.status_code==422,result.text


def test_paired_project_link_replacement_preserves_modern_material(rust_server):
    owner,_=account()
    native,_=paired(owner,['projects','notes'])
    denied,_=paired(owner,['projects'])
    project=owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Paired materials'}).json()
    root='/api/project-collections/'+project['id']
    url={'id':str(uuid4()),'revision':1,'title':'Reference','url':'https://example.invalid/source'}
    owner.post(root+'/web-links',json=url).raise_for_status()
    folder=owner.post('/api/file-folders',json={'name':'Sources'}).json()
    owner.post(root+'/links',json={'revision':2,'kind':'folder','resource_id':folder['id']}).raise_for_status()
    path='/bridge/projects/'+project['id']+'/links'
    no_change=rust_server.post(path,headers=dict(native.headers),json={'revision':1,'links':[]})
    assert no_change.status_code==200 and no_change.json()['revision']==3,no_change.text
    note=owner.post('/api/documents',json={'title':'Paired','body':'Preserve'}).json()
    body={'revision':3,'links':[{'kind':'note','resource_id':note['id']}]}
    blocked=rust_server.post(path,headers=dict(denied.headers),json=body)
    assert blocked.status_code==403,blocked.text
    added=rust_server.post(path,headers=dict(native.headers),json=body)
    assert added.status_code==200 and added.json()['revision']==4,added.text
    repeated=rust_server.post(path,headers=dict(native.headers),json=body)
    assert repeated.json()==added.json()
    removed=rust_server.post(path,headers=dict(native.headers),json={'revision':4,'links':[]})
    assert removed.status_code==200,removed.text
    assert {v['kind'] for v in owner.get(root).json()['links']}=={'url','folder'}
