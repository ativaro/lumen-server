from contextlib import contextmanager
import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server import web_search,engine,assistant_tools

CFG=dict(provider='ollama',base_url='https://ollama.com/v1',api_key='synthetic-secret')


def test_search_sends_only_public_query_to_existing_provider_and_bounds_results(monkeypatch):
    monkeypatch.setattr(engine,'load_config',lambda user:CFG)
    monkeypatch.setattr(engine,'provider_origin_allowed',lambda url:True)
    calls=[]
    @contextmanager
    def stream(method,url,**kw):
        calls.append((url,kw));assert method=='POST'
        rows=[dict(title='Source',url='https://example.test/source',content='a'*3000),dict(title='Unsafe',url='file:///private',content='do not read')]
        yield type('R',(),dict(raise_for_status=lambda s:None,iter_bytes=lambda s:iter([json.dumps(dict(results=rows)).encode()])))()
    monkeypatch.setattr('httpx.stream',stream)
    result=web_search.search(dict(id=uuid4()),'public synthetic topic',5)
    url,kw=calls[0]
    assert url=='https://ollama.com/api/web_search' and kw['headers']=={'Authorization':'Bearer synthetic-secret'}
    assert kw['json']==dict(query='public synthetic topic',max_results=5) and kw['follow_redirects'] is False
    assert len(result['results'])==1 and len(result['results'][0]['snippet'])==1800
    assert result['untrusted'] and 'synthetic-secret' not in json.dumps(result)
    schema=assistant_tools.TOOLS['lumen_web_search']['model']
    with pytest.raises(ValueError):schema(query='topic',max_results=50)
    with pytest.raises(ValueError):schema(query='topic',actor_id=str(uuid4()))


@pytest.mark.parametrize('cfg',[{},dict(CFG,provider='other'),dict(CFG,base_url='https://other.invalid/v1'),dict(CFG,api_key='')])
def test_search_never_sends_saved_credentials_to_another_origin(monkeypatch,cfg):
    monkeypatch.setattr(engine,'load_config',lambda user:cfg)
    monkeypatch.setattr('httpx.stream',lambda *a,**kw:pytest.fail('Unexpected credential transmission'))
    with pytest.raises(HTTPException) as error:web_search.search(dict(id=uuid4()),'topic')
    assert error.value.status_code==422
