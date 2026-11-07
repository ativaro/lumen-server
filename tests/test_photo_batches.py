from photo_fixtures import seed_previews
"""Batched thumbnails retain original, variant, task and live-session authority."""
import asyncio
import json
from types import SimpleNamespace
from uuid import UUID

import pytest
from starlette.requests import Request

from server import photo_batches
from server.auth import current_user
from server.db import connection
from test_auth import account
from test_photo_cache import prepared

pytestmark = pytest.mark.usefixtures('isolated_database')

def parts(content_type, content):
    from email.parser import BytesParser
    from email import policy
    message=BytesParser(policy=policy.default).parsebytes(b'Content-Type: '+content_type.encode()+b'\r\n\r\n'+content)
    return {part.get_param('name',header='content-disposition'):part.get_payload(decode=True) for part in message.iter_parts()}


def request(client):
    async def receive():
        return {'type':'http.request','body':b'','more_body':False}
    return Request({'type':'http','method':'GET','path':'/api/photos/thumbnails','query_string':b'',
                    'headers':[(b'cookie',('lumen_session='+client.cookies.get('lumen_session')).encode())],
                    'route':SimpleNamespace(path='/api/photos/thumbnails')},receive)


def test_batch_close_survives_concurrent_completion(monkeypatch):
    from concurrent.futures import Future
    releases=[]
    monkeypatch.setattr(photo_batches,'_slots',SimpleNamespace(release=lambda:releases.append(True)))
    batch=photo_batches._Batch();first,second=Future(),Future()
    batch.pending={first:'first',second:'second'}
    first.add_done_callback(lambda _:batch.pending.pop(second,None))
    batch.close();batch.close()
    assert first.cancelled() and second.cancelled()
    assert releases==[True] and not batch.pending


def two(owner, user):
    first, payload, _ = prepared(owner, user)
    row = owner.get('/api/files/'+first['id']).json()
    changed = owner.patch('/api/files/'+first['id'],json={'name':'batch-first.jpg','folder_id':row['folder_id'],'revision':row['revision']})
    assert changed.status_code==200,changed.text
    second,_,_=prepared(owner,user)
    return first,second,payload


def test_batch_uses_real_bytes_and_keeps_foreign_files_private(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    a,user=account(); b,other=account()
    first,second,payload=two(a,user); foreign,_,_=prepared(b,other)
    url='/api/photos/thumbnails?ids='+first['id']+'&ids='+second['id']
    response=a.get(url);assert response.status_code==200,response.text
    assert response.headers['cache-control']=='private, no-store'
    assert response.headers['content-type'].startswith('multipart/form-data; boundary=')
    rows=parts(response.headers['content-type'],response.content)
    assert set(rows)=={first['id'],second['id']}
    assert all(value==payload for value in rows.values())
    assert a.get(url+'&ids='+foreign['id']).status_code==404
    assert a.get('/api/photos/thumbnails?ids='+first['id']+'&ids='+first['id']).status_code==422
    assert a.get('/api/photos/thumbnails?'+'&'.join('ids='+first['id'] for _ in range(33))).status_code==422


@pytest.mark.parametrize('change',['library','original','variant','session'])
def test_stream_revalidates_before_more_bytes(monkeypatch,tmp_path,change):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account(); first,second,_=two(owner,user)
    async def read():
        req=request(owner)
        response=photo_batches.response([UUID(first['id']),UUID(second['id'])],req,current_user(req))
        iterator=response.body_iterator
        try:
            import re
            first_chunk=await anext(iterator)
            first_id=re.search(rb'name="([^"]+)"',first_chunk)[1].decode()
            pending=second['id'] if first_id==first['id'] else first['id']
            if change=='session':owner.post('/api/auth/logout')
            else:
                with connection() as db:
                    if change=='library':db.execute('UPDATE photo_libraries SET enabled=false WHERE (data_owner).user_id=%s',(user['id'],))
                    elif change=='original':db.execute('UPDATE files SET trashed=true WHERE id=%s',(pending,))
                    else:db.execute("UPDATE files SET purpose='user' WHERE id=(SELECT thumbnail_id FROM photos WHERE file_id=%s)",(pending,))
            rest=b''.join([chunk async for chunk in iterator])
            values=parts(response.headers['content-type'],first_chunk+rest)
            errors=json.loads(values['__errors'])
            assert errors['*'] in (401,403,404,409)
            assert pending not in values
        finally:await iterator.aclose()
        assert photo_batches._slots.acquire(blocking=False)
        photo_batches._slots.release()
    asyncio.run(read())


def test_mobile_area_and_hidden_task_binding_are_not_bypassed(monkeypatch,tmp_path):
    from uuid import uuid4
    from test_mobile_scopes import paired_mobile
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,mobile,device=paired_mobile()
    first,_,_=prepared(owner,user)
    url='/api/photos/thumbnails?ids='+first['id']
    assert mobile.get(url).status_code==200
    grants='/api/devices/'+device+'/data-access'
    revision=owner.get(grants).json()['revision']
    assert owner.put(grants,json={'areas':['notes'],'revision':revision}).status_code==200
    assert mobile.get(url).status_code==403
    other,_=account()
    task=other.post('/api/tasks',json={'kind':'assistant','prompt':'Synthetic binding','idempotency_key':str(uuid4())})
    assert task.status_code==200
    with connection() as db:
        db.execute('UPDATE tasks SET artifact_id=(SELECT thumbnail_id FROM photos WHERE file_id=%s) WHERE id=%s',
                   (first['id'],task.json()['id']))
    assert owner.get(url).status_code==403


def test_revoke_during_large_frame_stops_before_its_remaining_bytes(monkeypatch,tmp_path):
    from uuid import uuid4
    from photo_fixtures import private_owner
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();first,_,_=prepared(owner,user)
    with connection() as db:
        seed_previews(db,dict(id=uuid4(),generation=1,media_file=first['id'],data_owner=private_owner(user),actor_id=user['id']),
                           {'metadata':{'width':16,'height':12},'images':{'thumbnail':b'x'*(300*1024),'preview':b'x'*(300*1024)}})
    async def read():
        req=request(owner);response=photo_batches.response([UUID(first['id'])],req,current_user(req));iterator=response.body_iterator
        try:
            first_chunk=await anext(iterator)
            assert len(first_chunk.split(b'\r\n\r\n',1)[1])==photo_batches.CHUNK_BYTES
            owner.post('/api/auth/logout')
            rest=b''.join([chunk async for chunk in iterator])
            values=parts(response.headers['content-type'],first_chunk+rest)
            assert json.loads(values['__errors'])['*']==401
            assert b'x'*1024 not in rest
        finally:await iterator.aclose()
    asyncio.run(read())


def test_snapshot_coalesces_authority_and_metadata_into_one_read(monkeypatch,tmp_path):
    from contextlib import contextmanager
    from test_file_binding_roundtrips import CountQueries
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();first,second,_=two(owner,user)
    counts=[]
    @contextmanager
    def counted(identity):
        with connection(identity) as db:
            wrapped=CountQueries(db)
            yield wrapped
            counts.append(wrapped.calls)
    monkeypatch.setattr(photo_batches,'connection',counted)
    states,rows=photo_batches.snapshot([UUID(first['id']),UUID(second['id'])],user)
    assert len(states)==len(rows)==2
    assert counts==[1], 'A plain thumbnail batch must not issue per-file metadata/authority reads'


def test_large_catalogue_only_checks_requested_file_rows(monkeypatch,tmp_path):
    from contextlib import contextmanager
    from photo_fixtures import private_owner
    from photo_fixtures import seed_previews
    from test_photo_cache import JPEG
    from test_photos import upload
    from test_file_binding_roundtrips import CountQueries
    from uuid import uuid4

    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();ids=[]
    for i in range(32):
        source=upload(owner,private_owner(user),f'Batch {i}.png');ids.append(UUID(source['id']))
        with connection() as db:
            seed_previews(db,dict(id=uuid4(),generation=1,media_file=source['id'],data_owner=private_owner(user),actor_id=user['id']),
                    dict(metadata={'width':16,'height':12},images={'thumbnail':JPEG,'preview':JPEG}))
    with connection() as db:
        db.execute("""INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256)
            SELECT id,id,%s,%s,'Unrelated '||id,'image/png',0,repeat('0',64)
            FROM (SELECT gen_random_uuid() id FROM generate_series(1,1200)) seed""",(private_owner(user),user['id']))
        db.execute('ANALYZE files')
    statements=[]
    class Capture(CountQueries):
        def execute(self,*args,**kwargs):
            statements.append(args)
            return super().execute(*args,**kwargs)
    @contextmanager
    def captured(identity):
        with connection(identity) as db:yield Capture(db)
    monkeypatch.setattr(photo_batches,'connection',captured)
    assert len(photo_batches.snapshot(ids,user)[0])==32
    with connection(user['id']) as db:
        plan=db.execute('EXPLAIN (ANALYZE,FORMAT JSON) '+statements[0][0],statements[0][1]).fetchone()['QUERY PLAN'][0]['Plan']
    def nodes(node):
        yield node
        for child in node.get('Plans',[]):yield from nodes(child)
    files=[n for n in nodes(plan) if n.get('Relation Name')=='files']
    assert files and all(n['Node Type']!='Seq Scan' for n in files), 'Unrelated files must not pay per-row permission checks'
