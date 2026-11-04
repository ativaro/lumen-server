"""Real lifecycle metadata only: no model thoughts, arguments, output or credentials."""
from uuid import uuid4
from unittest.mock import MagicMock
import json

from psycopg.types.json import Jsonb
from server import engine
from server.data_ownership import DataOwner
from server.db import connection
from test_auth import account


def messages(status='running',tool='m_0123456789ab_read_counter'):
    return [dict(info=dict(id='msg-one',role='assistant'),parts=[
        dict(id='private-reason',type='reasoning',text='Private reasoning'),
        dict(id='private-text',type='text',text='Private interim text'),
        dict(id='part-one',type='tool',tool=tool,state=dict(status=status,input=dict(token='Private token'),output='Private output',error='Private error',title='Private title'))])]


def test_remote_and_skill_lifecycle_projection_is_bounded_and_has_no_private_parts():
    running=engine.native_activity(messages())
    assert len(running)==1 and running[0]['state']=='started'
    assert set(running[0])=={'id','name','state','error','source','created','finished'}
    assert running[0]['source']=='engine' and running[0]['error'] is None
    assert 'Private' not in json.dumps(running)
    done=engine.native_activity(messages('completed'))
    assert done[0]['id']==running[0]['id'] and done[0]['state']=='completed'
    assert engine.native_activity(messages('pending'))[0]['state']=='queued'
    assert engine.native_activity(messages('error'))[0]['state']=='failed'
    assert engine.native_activity(messages(tool='skill'))[0]['name']=='skill'
    assert engine.native_activity(messages(tool='lumen_lumen_system_status'))==[],'Internal receipts must not be counted twice'
    assert engine.native_activity(messages(tool='https://private/path'))==[]
    assert engine.native_activity(messages(status={'unexpected':'Private'}))==[]
    assert engine.native_activity([None,{'info':None,'parts':None}])==[]
    many=[dict(info=dict(id=str(i),role='assistant'),parts=[dict(id=str(i),type='tool',tool='skill',state=dict(status='completed'))]) for i in range(150)]
    assert len(engine.native_activity(many))==128
    assert engine.native_activity(messages()+messages())==running,'Duplicate snapshot rows must not duplicate calls'


def test_stored_activity_projection_whitelists_every_field():
    row=engine.native_activity(messages())[0]
    assert engine.activity_rows([dict(row,arguments={'password':'Private'},output='Private',reasoning='Private')])==[row]
    for changed in (dict(state='invented'),dict(name='private/path'),dict(id='Private capability')):
        assert engine.activity_rows([dict(row,**changed)])==[]


def test_only_changed_current_generation_tool_lifecycle_emits_existing_event(monkeypatch):
    event=MagicMock()
    monkeypatch.setattr('server.content.event',event)
    db=MagicMock()
    db.execute.return_value.rowcount=1
    manager=MagicMock()
    manager.__enter__.return_value=db
    monkeypatch.setattr(engine,'connection',lambda *_:manager)
    task=dict(id=uuid4(),actor_id=uuid4(),data_owner=DataOwner(uuid4()),generation=1)
    engine.record_native_trace(task,messages(),'test/model')
    engine.record_native_trace(task,messages(),'test/model')
    assert event.call_count==1
    engine.record_native_trace(task,messages('completed'),'test/model')
    assert event.call_count==2
    assert event.call_args.args[2:] == ('task.changed',{'id':str(task['id'])})
    stored=db.execute.call_args.args[1][0].obj
    assert 'Private' not in json.dumps(stored)
    assert "state='running'" in db.execute.call_args.args[0]
    db.execute.return_value.rowcount=0
    engine.record_native_trace({**task,'generation':2},messages('error'),'test/model')
    assert event.call_count==2
    engine.record_native_trace({**task,'_memory_learning':True},messages('error'),'test/model')
    assert event.call_count==2


def test_activity_route_merges_real_receipts_and_safe_remote_metadata_under_current_access(isolated_database):
    owner,user=account()
    stranger,_=account()
    task=owner.post('/api/tasks',json=dict(prompt='Synthetic lifecycle',idempotency_key=str(uuid4()))).json()
    rows=engine.native_activity(messages())
    with connection() as db:
        db.execute('UPDATE tasks SET engine_trace=%s WHERE id=%s',(Jsonb(dict(activity=rows,learning=dict(activity=rows),reasoning='Private')),task['id']))
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments) VALUES(%s,%s,%s,%s,'lumen_system_status','{}')",(uuid4(),task['id'],DataOwner(user['id']),user['id']))
    result=owner.get('/api/tasks/'+task['id']+'/tools')
    assert result.status_code==200
    public=result.json()
    assert len(public)==2 and public[0]['name']=='lumen_system_status' and public[1]==rows[0]
    assert 'Private' not in result.text and 'arguments' not in result.text
    assert stranger.get('/api/tasks/'+task['id']+'/tools').status_code==404
    owner.post('/api/auth/logout',json={})
    assert owner.get('/api/tasks/'+task['id']+'/tools').status_code==401


def test_activity_keeps_distinct_remote_observations_without_disclosing_stored_contents(isolated_database):
    owner, user = account()
    task = owner.post('/api/tasks', json=dict(prompt='Synthetic evidence', idempotency_key=str(uuid4()))).json()
    connection_id = uuid4()
    alias = 'm_' + connection_id.hex[:12] + '_read_counter'
    rows = engine.native_activity(messages('completed', alias))
    with connection() as db:
        db.execute('UPDATE tasks SET engine_trace=%s WHERE id=%s', (Jsonb(dict(activity=rows)), task['id']))
        db.execute("""INSERT INTO assistant_tool_calls
            (id,task_id,data_owner,actor_id,name,arguments,state,result,source_revisions,error)
            VALUES(%s,%s,%s,%s,%s,%s,'failed',%s,%s,%s)""", (
            uuid4(), task['id'], DataOwner(user['id']), user['id'], 'remote_mcp.' + str(connection_id) + '.read_counter',
            Jsonb({'secret': 'Private argument'}), Jsonb({'uncertain': True, 'content_cipher': 'Private ciphertext'}),
            Jsonb({'_remote_mcp': {'id': str(connection_id), 'tool': 'read_counter'}}), 'Private transport error'))
    result = owner.get('/api/tasks/' + task['id'] + '/tools')
    assert result.status_code == 200
    public = result.json()
    assert len(public) == 2, 'A shared tool name cannot prove that SDK and relay observed the same call'
    assert public[0]['name'] == alias and public[0]['source'] == 'receipt' and public[0]['uncertain'] is True
    assert public[1]['name'] == alias and public[1]['source'] == 'engine'
    assert 'Private' not in result.text and 'content_cipher' not in result.text and 'arguments' not in result.text


def test_activity_retains_local_uncertain_outcome_without_returning_tool_result(isolated_database):
    owner, user = account()
    task = owner.post('/api/tasks', json=dict(prompt='Synthetic local evidence', idempotency_key=str(uuid4()))).json()
    with connection() as db:
        db.execute("""INSERT INTO assistant_tool_calls
            (id,task_id,data_owner,actor_id,name,arguments,state,result)
            VALUES(%s,%s,%s,%s,'lumen_notes_create','{}','failed',%s)""", (
            uuid4(), task['id'], DataOwner(user['id']), user['id'],
            Jsonb({'uncertain': True, 'private_result': 'Private local content'})))
    result = owner.get('/api/tasks/' + task['id'] + '/tools')
    assert result.status_code == 200
    assert result.json()[0]['source'] == 'receipt' and result.json()[0]['uncertain'] is True
    assert 'Private local content' not in result.text and 'private_result' not in result.text
