"""Real native export API/task publication and independently reopened PDF bytes."""
import hashlib
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import pypdfium2 as pdfium
from test_compose_pdf_jobs import ready as ready, environment as environment
from test_compose_pdf_core import document
from test_rust_api import rust_server as rust_server, auth
from rust_tool_fixture import running,invoke
from server.db import connection
from server.files import immutable_file
from server.document_export import Export


@pytest.fixture
def export_ready(ready,monkeypatch,request,tmp_path):
    with connection() as db:
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",(ready['target'],))
    monkeypatch.setenv('LUMEN_READER_PYTHON',sys.executable)
    monkeypatch.setenv('LUMEN_READER_WORKER',str(Path(__file__).resolve().parents[1]/'server/resource_portion_worker.py'))
    rows=[]
    for name,pages in [('FIRST',2),('SECOND',1)]:
        path=tmp_path/(name+'.pdf')
        document(path,text=name.encode(),pages=pages)
        row=immutable_file(uuid4(),ready['user']['data_owner'],ready['user'],name+'.pdf',path.read_bytes(),mime='application/pdf')
        rows.append((row,path.read_bytes()))
    return request.getfixturevalue('rust_server'),ready,rows


def plan(rows,name='Derived.pdf'):
    return dict(name=name,sources=[dict(id=str(row['id']),revision=row['revision']) for row,_ in rows],
        pages=[dict(source=1,page=1,rotation=90),dict(source=0,page=2)])


def text(raw):
    with pdfium.PdfDocument(raw) as pdf:
        return '\n'.join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))


def active_ocr(pid):
    from time import monotonic,sleep
    def descendants(pid):
        children=set()
        try:
            for task in Path(f'/proc/{pid}/task').iterdir():
                try:
                    children.update(int(v) for v in (task/'children').read_text().split())
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            return []
        return list(children)+[p for child in children for p in descendants(child)]
    deadline=monotonic()+10
    while True:
        pids=descendants(pid)
        for child in pids:
            try:
                if Path(os.fsdecode(Path(f'/proc/{child}/cmdline').read_bytes().split(b'\0',1)[0])).name=='tesseract':
                    return pids
            except FileNotFoundError:
                pass
        assert monotonic()<deadline,'Actual OCR did not start'
        sleep(.005)


def long_ocr(rows):
    return dict(name='Must remain unpublished.pdf',sources=[dict(id=str(rows[0][0]['id']),revision=1)],
        pages=[dict(source=0,page=1,boxes=[[0,.9,.05,.95]])]*2000,ocr=True,operation_id=str(uuid4()))


def no_export(operation):
    with connection() as db:
        assert not db.execute('SELECT 1 FROM document_exports WHERE operation_id=%s',(operation,)).fetchone()
        assert db.execute('SELECT count(*) AS n FROM files').fetchone()['n']==2


def test_native_export_peer_disconnect_stops_real_ocr_without_publication(export_ready):
    import socket
    from time import monotonic,sleep
    rust,ready,rows=export_ready
    body=long_ocr(rows)
    raw=json.dumps(body).encode()
    headers={**auth(ready['owner']),'Content-Type':'application/json','Content-Length':str(len(raw)),'Host':'localhost'}
    wire=('POST /api/drive/documents/export HTTP/1.1\r\n'+''.join(f'{k}: {v}\r\n' for k,v in headers.items())+'\r\n').encode()+raw
    client=socket.create_connection((rust.base_url.host,rust.base_url.port),timeout=5)
    try:
        client.sendall(wire)
        pids=active_ocr(rust.rust_pid())
    finally:
        client.close()
    deadline=monotonic()+3
    for pid in pids:
        while Path(f'/proc/{pid}/stat').exists():
            try:
                if Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[0]=='Z':
                    break
            except FileNotFoundError:
                break
            assert monotonic()<deadline
            sleep(.02)
    no_export(body['operation_id'])


def test_native_export_source_change_during_real_ocr_withholds_result(export_ready):
    from concurrent.futures import ThreadPoolExecutor
    rust,ready,rows=export_ready
    body=long_ocr(rows)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(rust.post,'/api/drive/documents/export',headers=auth(ready['owner']),json=body,timeout=15)
        active_ocr(rust.rust_pid())
        row=rows[0][0]
        assert ready['owner'].patch('/api/files/'+str(row['id']),json={'revision':row['revision'],'name':row['name'],'trashed':True}).status_code==200
        result=future.result(timeout=5)
        assert result.status_code==409,result.text
    no_export(body['operation_id'])


def test_native_export_replays_actual_bytes_and_preserves_python_receipt_hash(export_ready):
    rust,ready,rows=export_ready
    owner=ready['owner']
    body=dict(plan(rows),operation_id=str(uuid4()))
    result=rust.post('/api/drive/documents/export',headers=auth(owner),json=body,timeout=30)
    assert result.status_code==200,result.text
    value=result.json()
    again=rust.post('/api/drive/documents/export',headers=auth(owner),json=body,timeout=10)
    assert again.status_code==200 and again.json()==value,again.text
    raw=rust.get('/api/files/'+value['file']['id']+'/content',headers=auth(owner)).content
    assert text(raw).index('SECOND')<text(raw).index('FIRST')
    with pdfium.PdfDocument(raw) as pdf:
        assert len(pdf)==2 and pdf[0].get_rotation()==90
    expected=hashlib.sha256(json.dumps(Export(**body).model_dump(mode='json',exclude={'operation_id'}),sort_keys=True).encode()).hexdigest()
    with connection() as db:
        receipt=db.execute('SELECT * FROM document_exports WHERE operation_id=%s',(body['operation_id'],)).fetchone()
        assert receipt['request_hash']==expected
    for row,original in rows:
        assert owner.get('/api/files/'+str(row['id'])+'/content').content==original
    changed=rust.post('/api/drive/documents/export',headers=auth(owner),json={**body,'name':'Other.pdf'})
    assert changed.status_code==409


def test_native_agent_export_is_bound_to_the_real_receipt(export_ready):
    _,ready,rows=export_ready
    task=running(ready['owner'],ready['user'])
    value=invoke(task,'lumen_drive_pdf_export',{'plan':plan(rows)})
    assert value['report']['pages']==2 and value['open_url'].endswith(value['file']['id'])
    assert 'SECOND' in text(ready['owner'].get('/api/files/'+value['file']['id']+'/content').content)


def test_native_export_reuses_a_real_predecessor_receipt_with_unicode_and_float_coordinates(export_ready):
    from server.document_export import export
    rust,ready,rows=export_ready
    body=dict(plan(rows,'Grüezi 漢字.pdf'),operation_id=str(uuid4()))
    body['pages']=[dict(source=0,page=1,boxes=[[1e-8,-0.0,.0001,.01]])]
    expected=export(Export(**body),ready['user'])
    result=rust.post('/api/drive/documents/export',headers=auth(ready['owner']),json=body,timeout=10)
    assert result.status_code==200,result.text
    from fastapi.encoders import jsonable_encoder
    assert result.json()==jsonable_encoder(expected)


def test_native_export_cannot_overwrite_existing_names_or_mutated_source_bytes(export_ready):
    rust,ready,rows=export_ready
    headers=auth(ready['owner'])
    body=dict(plan(rows),operation_id=str(uuid4()))
    first=rust.post('/api/drive/documents/export',headers=headers,json=body,timeout=30)
    assert first.status_code==200,first.text
    original=ready['owner'].get('/api/files/'+first.json()['file']['id']+'/content').content
    conflict=rust.post('/api/drive/documents/export',headers=headers,json={**body,'operation_id':str(uuid4())},timeout=30)
    assert conflict.status_code==409,conflict.text
    assert ready['owner'].get('/api/files/'+first.json()['file']['id']+'/content').content==original
    with connection() as db:
        db.execute('UPDATE files SET sha256=%s WHERE id=%s',('f'*64,rows[0][0]['id']))
    changed=rust.post('/api/drive/documents/export',headers=headers,json={**body,'operation_id':str(uuid4()),'name':'Other.pdf'},timeout=10)
    assert changed.status_code==409,changed.text


def test_native_export_isolated_actor_and_readonly_source_remain_independent(export_ready):
    from test_auth import account
    from test_drive_sharing import grant
    rust,ready,rows=export_ready
    other,user=account()
    source=rows[0][0]
    body=dict(name='Shared original copy.pdf',sources=[dict(id=str(source['id']),revision=source['revision'])],pages=[dict(source=0,page=1)],operation_id=str(uuid4()))
    denied=rust.post('/api/drive/documents/export',headers=auth(other),json=body)
    assert denied.status_code in (403,404),denied.text
    grant(ready['owner'],source,user)
    result=rust.post('/api/drive/documents/export',headers=auth(other),json=body,timeout=30)
    assert result.status_code==200,result.text
    with connection() as db:
        row=db.execute('SELECT data_owner,saved_from FROM files WHERE id=%s',(result.json()['file']['id'],)).fetchone()
        assert row['data_owner'].user_id==user['id'] and row['saved_from']==source['id']
    assert ready['owner'].get('/api/files/'+str(source['id'])+'/content').content==rows[0][1]


def test_native_export_rejects_stale_sources_unknown_recipe_and_unauthorized_request(export_ready):
    rust,ready,rows=export_ready
    owner=ready['owner']
    body=dict(plan(rows),operation_id=str(uuid4()))
    assert rust.post('/api/drive/documents/export',json=body).status_code in (401,403)
    for wrong in ({**body,'extra':True},{**body,'pages':[{'source':99,'page':1}]},{**body,'pages':[{'source':0,'page':1,'rotation':13}]}):
        assert rust.post('/api/drive/documents/export',headers=auth(owner),json=wrong).status_code==422
    source=rows[0][0]
    assert owner.patch('/api/files/'+str(source['id']),json={'revision':source['revision'],'name':'Renamed.pdf'}).status_code==200
    result=rust.post('/api/drive/documents/export',headers=auth(owner),json=body)
    assert result.status_code==409,result.text
