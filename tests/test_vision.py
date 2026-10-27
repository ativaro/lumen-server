import base64
from contextlib import contextmanager
import json
from uuid import uuid4
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from server import vision,engine,assistant_tools

CFG=dict(provider='example',base_url='https://model.example.invalid/v1',api_key='synthetic-secret',model='example/text',vision_model='example/vision')
IMAGE=dict(mime_type='image/jpeg',data=base64.b64encode(b'\xff\xd8synthetic').decode())


def test_expert_uses_only_configured_same_provider_and_returns_no_secret(monkeypatch):
    calls=[]
    @contextmanager
    def stream(method,url,**kw):
        calls.append((method,url,kw))
        yield type('Response',(),{'raise_for_status':lambda self:None,'iter_bytes':lambda self:iter([json.dumps(dict(choices=[dict(finish_reason='stop',message=dict(content='Visible red shape'))])).encode()])})()
    monkeypatch.setattr(engine,'provider_origin_allowed',lambda value:value==CFG['base_url'])
    monkeypatch.setattr('httpx.stream',stream)
    assert vision.infer(CFG,IMAGE,'Describe the shape')=='Visible red shape'
    method,url,kw=calls[0]
    assert url==CFG['base_url']+'/chat/completions' and kw['json']['model']=='vision'
    assert kw['headers']['Authorization']=='Bearer synthetic-secret' and not kw['follow_redirects']
    assert kw['json']['messages'][1]['content'][1]['image_url']['url'].startswith('data:image/jpeg;base64,')
    for cfg in ({**CFG,'vision_model':''},{**CFG,'vision_model':'other/model'},{**CFG,'base_url':'http://unapproved.invalid'}):
        with pytest.raises(HTTPException):vision.infer(cfg,IMAGE,'Question')
    assert len(calls)==1


@pytest.mark.parametrize('failure',['source_denied','source_changed','model_changed','source_revoked'])
def test_no_derived_result_survives_source_or_model_revocation(monkeypatch,failure):
    changed=[False]
    monkeypatch.setattr(engine,'load_config',lambda user:{**CFG,'vision_model':'example/other'} if changed[0] else CFG)
    infer=Mock(return_value='Derived description');monkeypatch.setattr(vision,'infer',infer)
    reads=0
    def reader():
        nonlocal reads
        reads+=1
        if failure=='source_denied' or failure=='source_revoked' and reads>1:raise HTTPException(403,'Revoked')
        if failure=='model_changed' and reads>1:changed[0]=True
        return dict(_image=IMAGE,evidence=dict(version=2 if failure=='source_changed' and reads>1 else 1),text='View',source={'id':'source'})
    with pytest.raises(HTTPException):vision.describe(dict(id=uuid4()),reader,'Question')
    assert infer.call_count==(0 if failure=='source_denied' else 1)


def test_derived_result_retains_evidence_without_pixel_payload(monkeypatch):
    monkeypatch.setattr(engine,'load_config',lambda user:CFG);monkeypatch.setattr(vision,'infer',lambda *args:'A red shape')
    result=vision.describe(dict(id=uuid4()),lambda:dict(_image=IMAGE,evidence={'sha256':'source-hash'},text='View',source={'kind':'file','id':'source','revision':1}), 'Describe')
    assert result['text']=='A red shape' and result['analysis_model']=='example/vision' and result['derived_analysis']
    assert result['evidence']=={'sha256':'source-hash'} and '_image' not in result and 'synthetic-secret' not in json.dumps(result)


def test_existing_image_choice_is_preserved_only_for_same_connection(monkeypatch):
    monkeypatch.setattr(engine,'provider_origin_allowed',lambda value:True)
    body=engine.Provider(provider='example',base_url=CFG['base_url'],model='new-text')
    assert engine.provider_config(body,CFG)['vision_model']=='example/vision'
    assert not engine.provider_config(body.model_copy(update={'base_url':'https://other.example.invalid/v1'}),CFG).get('vision_model')


def test_project_expert_cannot_use_global_drive_reader(monkeypatch):
    from server import project_chat
    monkeypatch.setattr(engine,'load_config',lambda user:CFG)
    monkeypatch.setattr(vision,'infer',lambda *args:'Source detail')
    scoped=Mock(return_value=dict(_image=IMAGE,evidence={'revision':1},source={'kind':'file','revision':1}))
    monkeypatch.setattr(project_chat,'read',scoped)
    monkeypatch.setattr(assistant_tools,'lumen_files_read',Mock(side_effect=AssertionError('Global source used')))
    identity=uuid4();assistant_tools.lumen_project_source_describe({},dict(id=uuid4()),uuid4(),identity,1,'Question')
    assert scoped.call_count==2 and scoped.call_args.args[2]==dict(id=str(identity),kind='file',revision=1,mode='reference')
    schema=assistant_tools.TOOLS['lumen_project_source_describe']['model']
    with pytest.raises(ValueError):schema(id=identity,revision=1,question='Q',actor_id=str(uuid4()))


def test_image_model_is_saved_only_after_real_pixel_probe_and_connection_cas(monkeypatch):
    stored=[];writes=[]
    class Cipher:
        def decrypt(self,value):return json.dumps(CFG).encode()
        def encrypt(self,value):stored.append(json.loads(value));return b'encrypted'
    class DB:
        def execute(self,sql,args):
            if sql.startswith('SELECT'):assert 'FOR UPDATE' in sql;return self
            writes.append((sql,args));return self
        def fetchone(self):return {'config_cipher':'encrypted'}
    @contextmanager
    def connection():yield DB()
    monkeypatch.setattr(vision,'connection',connection);monkeypatch.setattr(engine,'cipher',Cipher)
    monkeypatch.setattr(engine,'load_config',lambda user:CFG)
    def probe(cfg,image,prompt):
        from PIL import Image
        import io
        with Image.open(io.BytesIO(base64.b64decode(image['data']))) as pixels:assert pixels.size==(64,32)
        assert cfg['model']=='example/text' and cfg['vision_model']=='example/next-vision'
        return '{"left":"red","right":"blue"}'
    monkeypatch.setattr(vision,'infer',probe)
    assert vision.save_model(vision.VisionModel(model='next-vision'),{'id':uuid4()})['configured']
    assert len(writes)==1 and stored[0]['vision_model']=='example/next-vision' and stored[0]['model']=='example/text'
    monkeypatch.setattr(vision,'infer',lambda *args:'{"left":"blue","right":"red"}')
    with pytest.raises(HTTPException):vision.save_model(vision.VisionModel(model='bad-model'),{'id':uuid4()})
    assert len(writes)==1
