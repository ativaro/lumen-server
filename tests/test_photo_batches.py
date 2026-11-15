from photo_fixtures import seed_previews
"""Batched thumbnails retain original, variant, task and live-session authority."""
import asyncio
import json
from types import SimpleNamespace
from uuid import UUID

import pytest
from starlette.requests import Request

from database import connection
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


def test_batch_validators_recheck_authority_and_never_reuse_mismatched_bytes(monkeypatch,tmp_path):
    import hashlib
    from email.parser import BytesParser
    from email import policy
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();other,_=account()
    first,second,payload=two(owner,user)
    digest=hashlib.sha256(payload).hexdigest()
    query=[('ids',first['id']),('ids',second['id'])]
    response=owner.get('/api/photos/thumbnails',params=query)
    message=BytesParser(policy=policy.default).parsebytes(b'Content-Type: '+response.headers['content-type'].encode()+b'\r\n\r\n'+response.content)
    assert all(part['ETag']=='"'+digest+'"' for part in message.iter_parts())
    validators=[('etag',row['id']+':'+digest) for row in (first,second)]
    cached=owner.get('/api/photos/thumbnails',params=query+validators)
    message=BytesParser(policy=policy.default).parsebytes(b'Content-Type: '+cached.headers['content-type'].encode()+b'\r\n\r\n'+cached.content)
    assert all(part['X-Lumen-Not-Modified']=='1' and part.get_payload(decode=True)==b'' for part in message.iter_parts())
    assert other.get('/api/photos/thumbnails',params=query+validators).status_code==404
    changed=owner.get('/api/photos/thumbnails',params=query+[('etag',first['id']+':'+'0'*64)])
    assert parts(changed.headers['content-type'],changed.content)[first['id']]==payload
    assert owner.get('/api/photos/thumbnails',params=query+validators+validators).status_code==422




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






