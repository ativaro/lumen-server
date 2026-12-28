from uuid import uuid4
import json
import pytest
from test_auth import account
from test_code_library import make
from database import connection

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


def test_starring_after_a_language_change_preserves_the_tool_revision():
    from test_code_management import payload
    client, _ = account()
    for revision, language in enumerate(("de", "en")):
        client.put("/api/sync-preferences", json=dict(enabled=False, revision=revision,
                                                      profile=dict(language=language))).raise_for_status()
        if revision == 0:
            spec = dict(input="Text", output="Liste", rules=["Prüfen"])
            tool = make(client, definition=dict(tool_spec=json.dumps(spec)))
    saved = client.put("/api/code-library/" + tool["id"], json=payload(tool, favorite=True))
    saved.raise_for_status()
    assert saved.json()["definition"] == tool["definition"]
    assert saved.json()["revision"] == tool["revision"]
