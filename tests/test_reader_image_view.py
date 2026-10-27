from contextlib import contextmanager
from uuid import uuid4
import base64
import io
import subprocess
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient


def test_image_page_endpoint_keeps_version_and_source_grants(monkeypatch):
    from server import document_index,context,files
    from server.auth import current_user
    identity=uuid4();user={'id':uuid4()};checks=[]
    @contextmanager
    def connection(*args):yield object()
    monkeypatch.setattr(document_index,'connection',connection)
    monkeypatch.setattr(document_index,'mobile_lock',lambda *args:checks.append('device'))
    monkeypatch.setattr(files,'file_record',lambda *args:dict(id=identity,name='photo.HEIC',mime='image/heic',current=True,trashed=False))
    monkeypatch.setattr(files,'user_file',lambda row:None)
    monkeypatch.setattr(context,'mobile_source_access',lambda *args:checks.append('source'))
    def read(db,ref,*,offset,page):
        assert ref==dict(kind='file',id=identity,revision=3,mode='reference') and offset==0 and page==1
        return dict(text='View',_image=dict(mime_type='image/jpeg',data='synthetic'))
    monkeypatch.setattr(context,'read',read)
    app=FastAPI();app.include_router(document_index.router);app.dependency_overrides[current_user]=lambda:user
    client=TestClient(app);path=f'/api/drive/documents/{identity}/content'
    assert client.get(path,params=dict(revision=3,page=1)).json()['_image']['mime_type']=='image/jpeg'
    assert checks==['device','source','source','device']
    for values in (dict(revision=3,page=0),dict(revision=3,page=2001),dict(revision=3,page=1,offset=1)):
        assert client.get(path,params=values).status_code==422
    def denied(*args):raise HTTPException(404,'No source')
    monkeypatch.setattr(files,'file_record',denied)
    assert client.get(path,params=dict(revision=3,page=1)).status_code==404


def test_real_heic_returns_bounded_jpeg_without_requiring_ocr(tmp_path,monkeypatch):
    from PIL import Image
    from server.resource_text import read_portion
    source=tmp_path/'source.heic'
    subprocess.run(['/usr/bin/convert','-limit','thread','2','-size','32x24','xc:#d72a20','heic:'+str(source)],check=True,capture_output=True,timeout=20)
    original=source.read_bytes()
    result=read_portion(io.BytesIO(original),'image',page=1)
    image=result['_image'];pixels=base64.b64decode(image['data'],validate=True)
    assert image['mime_type']=='image/jpeg' and len(pixels)<=90000
    with Image.open(io.BytesIO(pixels)) as decoded:assert decoded.size==(32,24)
    assert source.read_bytes()==original
