from uuid import uuid4

from test_auth import account
from test_drive_sharing import create, grant
from server.db import connection


def test_drive_page_query_plan(monkeypatch, tmp_path, isolated_database, record_property):
    import json
    from server.db import TimedCursor
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    sample = create(user, 'Synthetic seed.txt')
    with connection() as db:
        db.execute("""INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,storage_target,updated)
            SELECT gen_random_uuid(),gen_random_uuid(),data_owner,author_id,'Synthetic '||n||'.txt',
                   mime,n,sha256,storage_target,now()-n*interval '1 second'
            FROM files CROSS JOIN generate_series(1,10000) AS n WHERE id=%s""", (sample['id'],))
        db.execute('ANALYZE files')
    observed=[]
    original=TimedCursor.execute
    def capture(cursor, query, params=None, **kwargs):
        if isinstance(query,str) and 'FROM files f WHERE f.purpose' in query:
            observed.append((query, params))
        return original(cursor,query,params,**kwargs)
    monkeypatch.setattr(TimedCursor,'execute',capture)
    response=owner.get('/api/drive/browse')
    assert response.status_code==200 and len(response.json()['items'])==100
    query, params=observed[-1]
    def plan():
        with connection(user['id']) as db:
            return db.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) '+query,params).fetchone()['QUERY PLAN'][0]
    after=plan()
    record_property('query_plan',json.dumps(dict(qualified=after,response_bytes=len(response.content))))
    assert 'files_drive_recent' in json.dumps(after)


def test_browse_is_bounded_sorted_searchable_and_permission_scoped(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    reader, other = account()
    folder = owner.post('/api/file-folders', json={'id': str(uuid4()), 'name': 'Docs', 'parent_id': None}).json()
    sample = create(user, 'File 000.txt')
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (folder['id'], sample['id']))
        db.execute("""INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,storage_target,folder_id)
            SELECT gen_random_uuid(),gen_random_uuid(),data_owner,author_id,'File '||lpad(n::text,3,'0')||'.txt',
                   mime,n,sha256,storage_target,folder_id FROM files CROSS JOIN generate_series(1,110) AS n WHERE id=%s""", (sample['id'],))
    create(other, 'Foreign.txt')
    def page(**params):
        response = owner.get('/api/drive/browse', params=params)
        assert response.status_code == 200, response.text
        return response.json()
    first, last = page(sort='name'), page(sort='name', offset=100)
    assert len(first['items']) == 100 and first['next_offset'] == 100
    assert len(last['items']) == 11 and last['next_offset'] is None
    assert len({f['id'] for f in first['items']+last['items']}) == 111
    assert first['items'][0]['name'] == 'File 000.txt'
    assert last['items'][-1]['name'] == 'File 110.txt'
    assert first['folders'][0]['count'] == 111
    assert not {'sha256', 'data_owner', 'storage_target'} & first['items'][0].keys()
    assert page(query='110')['items'][0]['name'] == 'File 110.txt'
    assert page(query='File %')['items'] == []
    assert page(filter='images')['items'] == []
    assert page(sort='size')['items'][0]['size'] == 110
    assert page(folder=str(uuid4()))['items'] == []
    assert page(scope='favorites')['items'] == []
    assert owner.put('/api/files/'+str(sample['id'])+'/favorite', json={'favorite': True}).status_code == 200
    assert len(page(scope='favorites')['items']) == 1
    grant(owner, sample, other)
    shared = reader.get('/api/drive/browse', params={'scope':'shared'}).json()['items']
    assert [f['id'] for f in shared] == [str(sample['id'])] and not shared[0]['can_write']
    assert len(reader.get('/api/drive/browse').json()['items']) == 1
    assert owner.get('/api/drive/browse', params={'sort':'name;DROP TABLE files'}).status_code == 422
