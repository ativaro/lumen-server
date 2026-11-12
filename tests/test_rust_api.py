"""Real HTTP parity for Rust-owned routes, using the existing isolated DB runner."""
import os
import signal
from pathlib import Path
import socket
import subprocess
import time
from uuid import uuid4

import httpx
import pytest

from server.db import connection, migrate
from test_auth import account
from test_desktop_app_session import connect
from test_mobile_scopes import paired_mobile
from test_rust_access import rust_test_database_url
from test_drive_sharing import create, grant, endpoint


@pytest.fixture
def rust_server(tmp_path, request,monkeypatch):
    url = rust_test_database_url()
    if 'LUMEN_SERVICE_KEY_FILE' not in os.environ:
        # Standalone fixtures must not reuse credentials from the development checkout.
        monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'service-keys/key'))
        from server.service_access import service_cipher
        service_cipher()
    migrate()
    root = Path(__file__).resolve().parents[1]
    if os.getenv('LUMEN_TEST_INSTALLED_PHOTOS') == '1':
        binary = Path('/usr/local/bin/lumen-backend')
    else:
        subprocess.run(['cargo', 'build', '--locked', '--quiet', '--manifest-path', str(root/'rust/Cargo.toml')], check=True, timeout=180)
        binary = Path(os.environ.get('CARGO_TARGET_DIR', root/'rust/target'))/'debug/lumen-backend'
    with socket.socket() as reserved:
        reserved.bind(('127.0.0.1', 0))
        port = reserved.getsockname()[1]
    env = {**os.environ, 'LUMEN_DATABASE_URL': url, 'LUMEN_RUST_LISTEN': f'127.0.0.1:{port}', 'LUMEN_ORIGIN': 'http://testserver'}
    with (tmp_path/'rust.log').open('w+') as log, httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=3) as client:
        process = subprocess.Popen([str(binary), 'api'], env=env, stdout=log, stderr=log)
        def wait_ready():
            deadline = time.monotonic()+6
            while True:
                assert process.poll() is None, 'Rust API exited during startup'
                try:
                    if client.get('/readyz').status_code == 204:
                        break
                except httpx.HTTPError:
                    pass
                assert time.monotonic() < deadline, 'Rust readiness timeout'
                time.sleep(.02)
        def restart():
            nonlocal process
            previous = process.pid
            process.kill()
            assert process.wait(timeout=3) == -signal.SIGKILL
            process = subprocess.Popen([str(binary), 'api'], env=env, stdout=log, stderr=log)
            wait_ready()
            return previous, process.pid
        client.rust_restart = restart
        client.rust_env = env
        client.rust_pid = lambda: process.pid
        def stop():
            if process.poll() is None:
                process.send_signal(getattr(request, 'param', signal.SIGTERM))
                try:
                    process.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                    pytest.fail('Rust API did not terminate within its drain bound')
        client.rust_stop = stop
        try:
            wait_ready()
            monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL',str(client.base_url).rstrip('/'))
            yield client
        finally:
            stop()
            log.seek(0)
            assert url not in log.read(), 'Database credential exposed'
        assert process.returncode == 0
    with socket.socket() as released:
        released.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        released.bind(('127.0.0.1', port))


def auth(client):
    return {'Cookie': 'lumen_session='+client.cookies.get('lumen_session'), 'Origin': 'http://testserver', 'X-Lumen-CSRF': client.headers['X-Lumen-CSRF']}


@pytest.mark.parametrize('rust_server', [signal.SIGINT], indirect=True)
def test_me_http_parity_and_revocation(rust_server):
    browser, user = account()
    _, _, _, _, desktop, _, _ = connect()
    _, _, mobile, _ = paired_mobile()
    for client in (browser, desktop, mobile):
        expected = client.get('/api/me')
        actual = rust_server.get('/api/me', headers=auth(client))
        assert actual.status_code == expected.status_code == 200
        assert actual.json() == expected.json()
        assert actual.headers['cache-control'] == 'no-store'
        assert len(actual.headers['x-request-id']) == 32
        timing = dict(part.strip().split(';dur=') for part in actual.headers['server-timing'].split(','))
        assert set(timing) == {'app', 'db_pool'}
        assert 0 <= float(timing['db_pool']) <= float(timing['app'])
        for name in ['x-frame-options', 'x-content-type-options', 'referrer-policy']:
            assert actual.headers[name] == expected.headers[name]
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    assert rust_server.get('/api/me', headers=auth(browser)).json() == browser.get('/api/me').json()
    anonymous = rust_server.get('/api/me')
    assert anonymous.status_code == 401
    assert 'db_pool;dur=0.000' in anonymous.headers['server-timing']
    assert rust_server.get('/api/me?workspace=obsolete', headers=auth(browser)).status_code == 410
    assert rust_server.head('/api/me', headers=auth(browser)).status_code == browser.head('/api/me').status_code == 405
    previous = auth(browser)
    assert browser.post('/api/auth/logout').status_code == 200
    assert rust_server.get('/api/me', headers=previous).status_code == 401


def test_browse_queries_do_not_scan_foreign_libraries(rust_server, record_property):
    import json
    import re

    owner, user = account()
    _, other = account()
    folder = owner.post('/api/file-folders', json={'name': 'Visible folder'}).json()['id']
    own = create(user, 'Visible.txt')
    foreign = create(other, 'Foreign.txt')
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (folder, own['id']))
        db.execute("""INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,storage_target)
            SELECT gen_random_uuid(),gen_random_uuid(),data_owner,author_id,'Foreign '||n||'.txt',
            mime,size,sha256,storage_target FROM files CROSS JOIN generate_series(1,3000) n WHERE id=%s""", (foreign['id'],))
        db.execute('ANALYZE files')
        db.execute('ANALYZE file_folders')
    actual = rust_server.get('/api/drive/browse', headers=auth(owner))
    assert actual.status_code == 200
    visible = next(row for row in actual.json()['folders'] if row['id'] == folder)
    assert visible['count'] == 1
    source = (Path(__file__).parents[1] / 'rust/src/drive.rs').read_text()
    statements = {
        'folder_count': re.search(r'r#"(SELECT to_jsonb\(folder\).*?)"#', source, re.S).group(1).replace('$1', 'false'),
        'recent': re.search(r'r#"(SELECT to_jsonb\(page\).*?)"#', source, re.S).group(1) + 'f.updated DESC,f.id LIMIT 101 OFFSET $9) page',
    }
    for name, statement in statements.items():
        for index, literal in enumerate(('false', 'NULL', "'recent'", "'all'", "'%%'", 'false', "''", 'false', '0'), 1):
            statement = statement.replace(f'${index}', literal)
        with connection(user['id']) as db:
            plan = db.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) '+statement).fetchone()['QUERY PLAN'][0]
        record_property(name+'_plan', json.dumps(plan))
        nodes = [plan['Plan']]
        files = []
        while nodes:
            node = nodes.pop()
            nodes.extend(node.get('Plans', []))
            if node.get('Relation Name') == 'files':
                files.append(node)
        assert files and all(node.get('Rows Removed by Filter', 0) < 10 for node in files), name


def test_drive_browse_http_parity(rust_server):
    from psycopg.types.json import Jsonb
    owner, user = account()
    reader, other = account()
    folder = owner.post('/api/file-folders', json={'name': 'Docs'}).json()
    sample = create(user, 'File 000.txt')
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (folder['id'], sample['id']))
        db.execute("UPDATE files SET created='2026-11-01T12:00:00.123400+00:00', updated='2026-11-01T12:00:00.123450+00:00' WHERE id=%s", (sample['id'],))
        db.execute("""INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,storage_target,folder_id)
            SELECT gen_random_uuid(),gen_random_uuid(),data_owner,author_id,'File '||lpad(n::text,3,'0')||'.txt',
                   mime,n,sha256,storage_target,folder_id FROM files CROSS JOIN generate_series(1,110) AS n WHERE id=%s""", (sample['id'],))
        from server.document_index import VERSION
        db.execute("INSERT INTO document_preparations(file_id,version,sha256,reader,state,resume) SELECT id,version,sha256,%s,'complete',jsonb_build_object('format','text','revision',revision,'bookmark',NULL) FROM files WHERE id=%s", (VERSION,sample['id']))
        db.execute("INSERT INTO document_sections(file_id,offset_start,payload) VALUES(%s,0,%s)", (sample['id'], Jsonb({'text': 'Synthetic amberneedle document for the comparison.', 'blocks': [{'start': 0, 'end': 48, 'location': {'page': 2}}]})))
    create(other, 'Foreign.txt')
    image = create(user, 'Picture.png')
    trash = create(user, 'Trash.txt')
    special = create(user, '100%_Öl.txt')
    with connection() as db:
        db.execute("UPDATE files SET mime='image/png' WHERE id=%s", (image['id'],))
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (trash['id'],))
    assert owner.put('/api/files/'+str(sample['id'])+'/favorite', json={'favorite': True}).status_code == 200
    sharing = grant(owner, sample, other)
    cases = [{}, {'sort': 'name'}, {'sort': 'name', 'offset': 100}, {'sort': 'size'}, {'query': '110'}, {'query': 'amberneedle'}, {'query': '100%_öl'}, {'query': 'File %'}, {'filter':'images'}, {'filter':'docs'}, {'scope':'favorites'}, {'scope':'shared'}, {'scope':'recent'}, {'scope':'trash'}, {'folder':folder['id']}, {'folder':str(uuid4())}]
    for client in (owner, reader):
        for params in cases:
            expected = client.get('/api/drive/browse', params=params)
            actual = rust_server.get('/api/drive/browse', params=params, headers=auth(client))
            assert actual.status_code == expected.status_code == 200, (params, actual.text)
            assert actual.json() == expected.json(), params
            assert actual.headers['cache-control'] == 'no-store'
    assert rust_server.get('/api/drive/browse', params={'query':'100%_öl'}, headers=auth(owner)).json()['items'][0]['id'] == str(special['id'])
    for params in [{'sort':'name;DROP TABLE files'}, {'scope':'unknown'}, {'offset':-1}, {'offset':2147483648}, {'folder':'bad'}, {'query':'x'*201}, {'filter':'none'}]:
        assert rust_server.get('/api/drive/browse', params=params, headers=auth(owner)).status_code == owner.get('/api/drive/browse', params=params).status_code == 422
    assert owner.delete(endpoint('file', sample['id'])+'/'+sharing['id'], params={'revision':1}).status_code == 200
    assert rust_server.get('/api/drive/browse', params={'scope':'shared'}, headers=auth(reader)).json()['items'] == []


def test_browse_mobile_grants_and_desktop_app_denial(rust_server):
    from server.data_ownership import DataOwner
    from test_photos import upload
    owner, user, mobile, identity = paired_mobile()
    photo = upload(owner, DataOwner(user['id']))
    plain = create(user, 'Plain.txt')
    path = '/api/devices/'+identity+'/data-access'
    for areas in [['drive'], ['drive', 'photos'], ['notes']]:
        update = owner.put(path, json={'areas':areas, 'revision':owner.get(path).json()['revision']})
        assert update.status_code == 200, update.text
        expected = mobile.get('/api/drive/browse')
        actual = rust_server.get('/api/drive/browse', headers=auth(mobile))
        assert actual.status_code == expected.status_code
        if expected.status_code == 200:
            assert actual.json() == expected.json()
            assert {r['id'] for r in actual.json()['items']} == ({str(plain['id']), photo['id']} if 'photos' in areas else {str(plain['id'])})
        expected = mobile.get('/api/drive/inventory')
        actual = rust_server.get('/api/drive/inventory', headers=auth(mobile))
        assert actual.status_code == expected.status_code
        if expected.status_code == 200:
            assert actual.json() == expected.json()
    _, _, _, _, desktop, _, _ = connect()
    assert desktop.get('/api/drive/browse').status_code == 403
    assert rust_server.get('/api/drive/browse', headers=auth(desktop)).status_code == 403
    assert rust_server.get('/api/drive/inventory', headers=auth(desktop)).status_code == desktop.get('/api/drive/inventory').status_code == 403


def test_browse_project_owner_pruning_keeps_rls_and_revocation(rust_server):
    from server.files import immutable_file
    from test_project_collections import shared_project

    _, owner = account()
    reader, person = account()
    project = shared_project(owner, person)
    visible = immutable_file(uuid4(), project['data_owner'], owner, 'Project file', b'Synthetic')
    private = create(owner, 'Private file from same owner')
    for scope in ('all', 'recent', 'shared', 'trash'):
        expected = reader.get('/api/drive/browse', params={'scope': scope})
        actual = rust_server.get('/api/drive/browse', params={'scope': scope}, headers=auth(reader))
        assert actual.status_code == expected.status_code == 200
        assert actual.json() == expected.json()
        ids = {row['id'] for row in actual.json()['items']}
        assert str(private['id']) not in ids
        assert (str(visible['id']) in ids) == (scope in ('recent', 'shared'))
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (project['id'], person['id']))
    assert rust_server.get('/api/drive/browse', params={'scope': 'recent'}, headers=auth(reader)).json()['items'] == []


def test_drive_inventory_and_native_search_parity(rust_server,tmp_path):
    from test_project_sync import paired
    from psycopg.types.json import Jsonb
    owner, user = account()
    reader, other = account()
    native, device = paired(owner, ['drive'])
    native_reader, _ = paired(reader, ['drive'])
    folder = owner.post('/api/file-folders', json={'name':'Nested'}).json()
    sample = create(user, 'Quarterly100%_Öl.txt')
    child = create(user, 'Second.txt')
    invisible = create(other, 'Invisible.txt')
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (folder['id'], child['id']))
        db.execute("INSERT INTO document_preparations(file_id,version,sha256,reader,state) SELECT id,version,sha256,2,'complete' FROM files WHERE id=%s", (sample['id'],))
        db.execute("INSERT INTO document_sections(file_id,offset_start,payload) VALUES(%s,0,%s)", (sample['id'], Jsonb({'text':'Synthetic riverneedle report', 'blocks':[{'start':0,'end':28,'location':{'page':3}}]})))
    sharing = grant(owner, sample, other)
    for client, path, headers in [(owner,'/api/drive/inventory',auth(owner)), (reader,'/api/drive/inventory',auth(reader)),
            (native,'/bridge/drive/inventory',{'Authorization':native.headers['Authorization']}),
            (native_reader,'/bridge/drive/inventory',{'Authorization':native_reader.headers['Authorization']})]:
        for params in [{}, {'limit':1}, {'limit':500}, {'after':str(sample['family'])}]:
            expected = client.get(path, params=params)
            actual = rust_server.get(path, params=params, headers=headers)
            assert actual.status_code == expected.status_code == 200, actual.text
            assert actual.json() == expected.json()
        cursor = rust_server.get(path, headers=headers).json()['cursor']
        bridge = native if client in (owner,native) else native_reader
        # The cursor is reused by the still-Python delta route, with each client's capabilities.
        if client in (native,native_reader):
            changes = bridge.get('/bridge/drive/changes', params={'cursor':cursor})
            assert changes.status_code == 200, changes.text
            assert changes.json()['items'] == []
        first = rust_server.get(path, params={'limit':1}, headers=headers).json()
        seen = [first['items'][0]['id']]
        while first['next']:
            first = rust_server.get(path, params={'limit':1,'after':first['next']}, headers=headers).json()
            assert first['folders'] == []
            seen.extend(row['id'] for row in first['items'])
        assert len(seen) == len(set(seen)) == 2
    headers = {'Authorization':native.headers['Authorization']}
    for query in ['', 'Quarterly', 'riverneedle', '100%_öl', '%', 'Invisible']:
        for offset in [0,1,5000]:
            params = {'query':query,'offset':offset}
            actual = rust_server.get('/bridge/drive/search', params=params, headers=headers)
            expected = native.get('/bridge/drive/search', params=params)
            assert actual.status_code == expected.status_code == 200, actual.text
            assert actual.json() == expected.json()
            assert str(invisible['id']) not in actual.text
    before = rust_server.get('/bridge/drive/inventory', headers={'Authorization':native_reader.headers['Authorization']}).json()
    assert str(sample['id']) in {r['id'] for r in before['items']}
    assert owner.delete(endpoint('file', sample['id'])+'/'+sharing['id'], params={'revision':1}).status_code == 200
    after = rust_server.get('/bridge/drive/inventory', headers={'Authorization':native_reader.headers['Authorization']}).json()
    assert str(sample['id']) not in {r['id'] for r in after['items']}
    assert before['cursor'].split(':')[1] != after['cursor'].split(':')[1]
    for path, params in [('/api/drive/inventory',{'limit':0}),('/api/drive/inventory',{'limit':501}),('/api/drive/inventory',{'after':'wrong'}),('/bridge/drive/search',{'offset':5001}),('/bridge/drive/search',{'query':'x'*201})]:
        client = native if path.startswith('/bridge') else owner
        actual = rust_server.get(path, params=params, headers=headers if client is native else auth(owner))
        assert actual.status_code == client.get(path, params=params).status_code == 422
    assert rust_server.get('/api/me', headers=headers).status_code == 401
    assert rust_server.get('/bridge/drive/inventory', headers=auth(owner)).status_code == 401
    for value in ['Bearer ', 'Bearer wrong', 'Basic wrong', 'Bearer '+'x'*201]:
        request_headers = {'Authorization':value}
        # HTTP clients reject trailing whitespace, so the empty token uses the bare scheme.
        if value == 'Bearer ':
            request_headers['Authorization'] = 'Bearer'
        expected = native.get('/bridge/drive/inventory', headers=request_headers)
        actual = rust_server.get('/bridge/drive/inventory', headers=request_headers)
        assert actual.status_code == expected.status_code == 401
        assert actual.json() == expected.json()
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device['id'],))
    assert rust_server.get('/bridge/drive/search', headers=headers).status_code == native.get('/bridge/drive/search').status_code == 403
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    assert rust_server.get('/bridge/drive/inventory', headers=headers).status_code == native.get('/bridge/drive/inventory').status_code == 401
    import json
    log=(tmp_path/'rust.log').read_text()
    for private in [headers['Authorization'],auth(owner)['Cookie'],auth(reader)['Cookie'],'riverneedle','Quarterly100',str(sample['id'])]:
        assert private not in log
    records=[json.loads(line) for line in log.splitlines() if line.startswith('{')]
    assert records and all(set(row)=={'event','request_id','route','method','status','duration_ms','db_pool_ms'} for row in records)
    assert all(0 <= row['db_pool_ms'] <= row['duration_ms'] for row in records)


def test_folders_destinations_files_and_usage_parity(rust_server):
    from server.data_ownership import DataOwner
    from test_project_sync import paired
    owner, user = account()
    reader, other = account()
    assert owner.post('/api/file-folders',json={'name':'Owned folder'}).status_code==200
    shared = owner.post('/api/file-folders',json={'name':'Shared folder'}).json()
    sample = create(user,'Owned.txt')
    share_file = create(user,'Nested.txt')
    hidden = create(user,'Hidden.txt')
    outsider = create(other,'Other.txt')
    grant(owner,shared,other,kind='folder')
    _, device = paired(owner,['drive'])
    _, other_device = paired(reader,['drive'])
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(shared['id'],share_file['id']))
        db.execute('UPDATE files SET trashed=true WHERE id=%s',(hidden['id'],))
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note','Synthetic','äöü')",(uuid4(),DataOwner(user['id']),user['id']))
        for value, size in [(device,1234),(other_device,987654)]:
            db.execute("INSERT INTO storage_backup_objects(device_id,path,size,sha256) VALUES(%s,'synthetic',%s,%s)",(value['id'],size,'a'*64))
    cases=[('/api/file-folders',{}),('/api/files-storage',{}),('/api/files',{}),('/api/files',{'trash':True}),
        ('/api/files',{'destination':True}),('/api/files',{'destination':True,'folder':shared['id']}),
        ('/api/files',{'name':'Owned.txt'}),('/api/files',{'folder':shared['id']}),
        ('/api/file-destinations',{}),('/api/file-destinations',{'personal':True}),
        ('/api/file-destinations',{'file':[str(sample['id']),str(share_file['id'])]}),
        ('/api/file-destinations',{'file':[str(outsider['id']),str(share_file['id'])]}),
        ('/api/file-destinations',{'file':[str(share_file['id']),str(share_file['id'])]}),
        ('/api/file-destinations',{'folder':shared['id']}),('/api/file-destinations',{'folder':str(uuid4())}),
        ('/api/file-destinations',{'library':str(uuid4())}),('/api/files',{'destination':True,'folder':str(uuid4())})]
    for client in [owner,reader]:
        for path,params in cases:
            expected=client.get(path,params=params)
            actual=rust_server.get(path,params=params,headers=auth(client))
            assert actual.status_code==expected.status_code, (path,params,actual.text,expected.text)
            assert actual.json()==expected.json(), (path,params,actual.text,expected.text)
    usage=rust_server.get('/api/files-storage',headers=auth(owner)).json()
    assert usage['backups']==1234 and usage['knowledge']==6 and not usage['backups_complete']
    # Empty storage, malformed selection and no cross-app access.
    empty, _=account()
    assert rust_server.get('/api/files-storage',headers=auth(empty)).json()==empty.get('/api/files-storage').json()
    for path,params in [('/api/files',{'trash':'maybe'}),('/api/files',{'name':'x'*201}),('/api/file-destinations',{'file':[str(sample['id'])]*1001}),('/api/file-destinations',{'personal':'maybe'})]:
        assert rust_server.get(path,params=params,headers=auth(owner)).status_code==owner.get(path,params=params).status_code==422
    _, _, _, _, desktop, _, _=connect()
    for path in ['/api/files','/api/file-folders','/api/file-destinations','/api/files-storage']:
        assert rust_server.get(path,headers=auth(desktop)).status_code==desktop.get(path).status_code==403


def test_mobile_list_photo_visibility(rust_server):
    from server.data_ownership import DataOwner
    from test_photos import upload
    owner,user,mobile,identity=paired_mobile()
    photo=upload(owner,DataOwner(user['id']))
    create(user,'Readable.txt')
    path='/api/devices/'+identity+'/data-access'
    library=owner.get('/api/photos/settings').json()['libraries'][0]
    for areas in [['drive'],['drive','photos'],['notes']]:
        assert owner.put(path,json={'areas':areas,'revision':owner.get(path).json()['revision']}).status_code==200
        cases=[('/api/files',{}),('/api/file-folders',{}),('/api/files-storage',{}),('/api/file-destinations',{}),
            ('/api/file-destinations',{'file':photo['id']}),('/api/file-destinations',{'library':library['id']}),
            ('/api/files',{'destination':True,'folder':library['folder_id']})]
        for route,params in cases:
            expected=mobile.get(route,params=params)
            actual=rust_server.get(route,params=params,headers=auth(mobile))
            assert actual.status_code==expected.status_code,(route,params,actual.text,expected.text)
            if 'drive' in areas:
                assert actual.json()==expected.json(),(route,params,actual.text,expected.text)
