"""Existing tool editor and tests use Code's durable pure-task delegation."""
from uuid import UUID, uuid4

import pytest
from psycopg import sql

from server.db import connection
from test_desktop_code_delegation import environment


SPEC='{"input":"Text","output":"Liste offener Fragen","rules":["Nenne offene Punkte."]}'


def instructions(value):
    """Test oracle of the saved tool prompt; the native library owner renders it from tool_spec."""
    return (('Eingabe: '+value['input']+'\n\n') if value['input'].strip() else '')+'\n'.join(
        f'{i+1}. {rule}' for i,rule in enumerate(value['rules']))+(('\n\nErgebnis: '+value['output']) if value['output'].strip() else '')


def tool(code):
    import json
    response=code.post('/api/code-library',json={'kind':'tool','title':'Lumen Prüfwerkzeug',
                       'definition':{'prompt':'','tool_spec':SPEC}})
    assert response.status_code==200,response.text
    assert response.json()['definition']['prompt']==instructions(json.loads(SPEC))
    return response.json()


def submit_test(code,item,key=None):
    return code.post('/api/code-library/'+item['id']+'/tool-test',json={
        'spec':SPEC,'input':'Lumen Testeingabe','idempotency_key':key or str(uuid4())})


def test_existing_tool_editor_can_read_usages_and_save_current_rules():
    owner,user,device,native,code,actor=environment()
    item=tool(code)
    usages=code.get('/api/code-library/'+item['id']+'/tool-usages')
    assert usages.status_code==200 and usages.json()==[],usages.text
    body={k:item[k] for k in ('kind','title','description','definition','project_id','favorite','archived','revision')}
    body['title']='Lumen geprüfte Regeln'
    saved=code.put('/api/code-library/'+item['id'],json={**body,'adopt':[]})
    assert saved.status_code==200 and saved.json()['title']==body['title'],saved.text


def test_tool_example_runs_once_after_ui_expiry_and_is_readable_in_a_fresh_code_session(monkeypatch):
    from server.task_execution import execute
    from test_desktop_app_scopes import app_client
    owner,user,device,native,code,actor=environment()
    item=tool(code);key=str(uuid4());response=submit_test(code,item,key)
    assert response.status_code==200,response.text
    task=response.json()
    assert submit_test(code,item,key).json()['id']==task['id']
    with connection(user['id']) as db:
        row=db.execute('SELECT * FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert row['kind']=='text_transform' and row['tool_device_id']==UUID(device['id'])
        assert not row['tools_enabled'] and not row['attachments'] and not row['service_refs']
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",(actor['csrf'],))
    calls=[]
    monkeypatch.setattr('server.task_execution.respond',lambda *args:(calls.append(args[0]['id']) or 'Lumen Beispiel geprüft'))
    execute(UUID(task['id']));execute(UUID(task['id']))
    assert calls==[UUID(task['id'])]
    fresh=app_client(native,user,device,'code')
    result=fresh.get('/api/tasks/'+task['id'])
    assert result.status_code==200 and result.json()['result']=='Lumen Beispiel geprüft',result.text


def test_example_needs_tasks_and_original_grant_cannot_be_regranted(monkeypatch):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment(('code','notes'))
    item=tool(code)
    assert submit_test(code,item).status_code==403
    owner,user,device,native,code,actor=environment()
    item=tool(code);response=submit_test(code,item)
    assert response.status_code==200,response.text
    task=response.json();path='/api/devices/'+device['id']+'/data-access'
    before=owner.get(path).json();removed=owner.put(path,json={'areas':['notes'],'revision':before['revision']}).json()
    assert owner.put(path,json={'areas':['code','tasks','notes'],'revision':removed['revision']}).status_code==200
    monkeypatch.setattr('server.task_execution.respond',lambda *args:pytest.fail('No model call after revoke/regrant'))
    execute(UUID(task['id']))
    with connection(user['id']) as db:
        row=db.execute('SELECT state,result FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert row['state']=='cancelled' and not row['result']


@pytest.mark.parametrize('field,value',[('prompt','Changed after binding'),('tools_enabled',True),('kind','assistant')])
def test_example_contract_cannot_gain_tool_execution_or_change_input(monkeypatch,field,value):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment()
    item=tool(code);response=submit_test(code,item)
    assert response.status_code==200,response.text
    task=response.json()
    with connection(user['id']) as db:
        db.execute(sql.SQL('UPDATE tasks SET {}=%s WHERE id=%s').format(sql.Identifier(field)),(value,task['id']))
    monkeypatch.setattr('server.task_execution.respond',lambda *args:pytest.fail('No model call for changed contract'))
    execute(UUID(task['id']))
    assert code.get('/api/tasks/'+task['id']).status_code==403


def test_code_readback_never_adopts_a_pdf_task_even_with_a_matching_catalogue_key():
    owner,user,device,native,code,actor=environment()
    item=tool(code)
    unrelated=owner.post('/api/tasks',json={'prompt':'Lumen unrelated','idempotency_key':str(uuid4())}).json()
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET kind='compose_pdf',idempotency_key=%s WHERE id=%s",
                   ('code:'+item['id']+':'+str(uuid4()),unrelated['id']))
    assert code.get('/api/tasks/'+unrelated['id']).status_code==403


def test_general_tool_descriptions_and_twelve_rules_roundtrip_without_rewriting_spec():
    import json
    owner,user,device,native,code,actor=environment()
    value=dict(input='Notizen, Termine und Projektdaten',output='Ein Wochenplan und Aufgabenvorschläge',rules=[f'Prüfe Punkt {i}.' for i in range(12)])
    raw=json.dumps(value,ensure_ascii=False,indent=2)
    response=code.post('/api/code-library',json={'kind':'tool','title':'Projekt planen','definition':{'tool_spec':raw,'prompt':instructions(value)}})
    assert response.status_code==200,response.text
    item=response.json()
    body={k:item[k] for k in ('kind','title','description','definition','project_id','favorite','archived','revision')}
    body['title']='Projekt planen – umbenannt'
    saved=code.put('/api/code-library/'+item['id'],json={**body,'adopt':[]})
    assert saved.status_code==200,saved.text
    assert saved.json()['definition']==item['definition']
    trial=code.post('/api/code-library/'+item['id']+'/tool-test',json={'spec':raw,'input':'Projektstart am Montag','idempotency_key':str(uuid4())})
    assert trial.status_code==200,trial.text
    with connection(user['id']) as db:
        row=db.execute('SELECT tools_enabled,attachments,service_refs FROM tasks WHERE id=%s',(trial.json()['id'],)).fetchone()
    assert not row['tools_enabled'] and not row['attachments'] and not row['service_refs']
