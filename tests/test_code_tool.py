from uuid import uuid4
import json
import pytest
from test_auth import account
from test_code_library import make
from server.db import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_structured_rules_and_unsaved_test_are_actual_and_tool_free():
    a,_=account();b,_=account();entry=make(a);url='/api/code-library/'+entry['id']
    spec={'input':'PDF oder Text','output':'Prüfbericht mit Fundstellen','rules':['Beträge prüfen']}
    updated=a.put(url,json={**{k:entry[k] for k in ('kind','title','description','project_id','revision')},'definition':{'prompt':'Wrong prompt','tool_spec':json.dumps(spec)}})
    assert updated.status_code==200,updated.text
    assert 'Beträge prüfen' in updated.json()['definition']['prompt'] and 'Wrong prompt' not in updated.json()['definition']['prompt']
    spec['rules']=['Nach Terminen suchen']
    req={'spec':json.dumps(spec),'input':'Betrag 42 CHF, ohne Termin.','idempotency_key':uuid4().hex}
    response=a.post(url+'/tool-test',json=req);assert response.status_code==200,response.text
    assert a.post(url+'/tool-test',json=req).json()['id']==response.json()['id']
    assert b.post(url+'/tool-test',json=req).status_code==404
    with connection() as db:
        task=db.execute('SELECT * FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()
        assert task['kind']=='text_transform'
        assert not task['tools_enabled'] and not task['service_refs'] and not task['attachments']
        assert 'Nach Terminen suchen' in task['prompt'] and '42 CHF' in task['prompt']
    assert a.get(url).json()['definition']==updated.json()['definition']
    assert a.post(url+'/tool-test',json={**req,'spec':json.dumps({**spec,'rules':[]})}).status_code==422


@pytest.mark.parametrize('channel', ['browser', 'mobile', 'code'])
def test_selected_adoption_updates_frozen_steps_and_pauses_only_selected_routine(channel):
    from test_code_creation import plan as flow
    from test_code_project_readers import credential
    from test_code_project_runs import grant_native
    a,user=account();tool=make(a);p=flow();p['steps'][0].update(tool_id=tool['id'],tool_revision=tool['revision'])
    first=make(a,'automation',definition={'flow':json.dumps(p)});second=make(a,'automation',definition={'flow':json.dumps(p)})
    client,principal,_=credential((a,user),channel,['code','tasks'])
    usages=client.get('/api/code-library/'+tool['id']+'/tool-usages');assert usages.status_code==200,usages.text
    assert {u['id'] for u in usages.json()}=={first['id'],second['id']}
    body={k:tool[k] for k in ('kind','title','description','project_id','revision')};body.update(definition={'prompt':'New instruction'},adopt=[{'id':first['id'],'revision':first['revision']}])
    r=a.put('/api/code-library/'+tool['id'],json=body);assert r.status_code==200,r.text
    f=json.loads(a.get('/api/code-library/'+first['id']).json()['definition']['flow']);s=json.loads(a.get('/api/code-library/'+second['id']).json()['definition']['flow'])
    assert f['steps'][0]['prompt']=='New instruction' and f['steps'][0]['tool_revision']==2
    assert s['steps'][0]['tool_revision']==1
    assert a.put('/api/code-library/'+tool['id'],json=body).status_code==409
    other,_=account();hidden=make(other)
    assert client.get('/api/code-library/'+hidden['id']+'/tool-usages').status_code==404
    if channel!='browser':
        grant_native(a,principal['device_id'],['tasks'])
        assert client.get('/api/code-library/'+tool['id']+'/tool-usages').status_code==403


@pytest.mark.parametrize('channel', ['mobile', 'code'])
def test_tool_usages_rechecks_device_after_actual_response_serialization(monkeypatch,channel):
    from contextlib import contextmanager
    from fastapi.responses import JSONResponse
    from server import code_app_drafts
    from test_code_project_readers import credential
    owner,user=account();tool=make(owner)
    client,principal,_=credential((owner,user),channel,['code','tasks'])
    active=[];rendered=[]
    @contextmanager
    def observed(actor):
        with connection(actor) as db:
            active.append(db)
            yield db
    def serialize(*args,**kwargs):
        response=JSONResponse(*args,**kwargs)
        assert response.body==b'[]'
        with active[-1].transaction():
            active[-1].execute('RESET ROLE')
            active[-1].execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(principal['device_id'],))
            active[-1].execute('SET LOCAL ROLE lumen_app')
        rendered.append(response)
        return response
    monkeypatch.setattr(code_app_drafts,'connection',observed)
    monkeypatch.setattr(code_app_drafts,'JSONResponse',serialize,raising=False)
    response=client.get('/api/code-library/'+tool['id']+'/tool-usages')
    assert rendered and response.status_code==403
