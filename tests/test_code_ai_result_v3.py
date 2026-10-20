import json
import pytest
from test_auth import account
from test_code_block_v3 import node,plan
from test_code_runtime_v3 import entry,start,advance
from server.db import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


@pytest.mark.parametrize('raw',['```json```','```{"text":"ok"}```','['*1100+'0'+']'*1100])
def test_malformed_child_answer_checkpoints_failure_and_dispatcher_continues(monkeypatch,raw):
    from server.worker import execute
    from server.code_block_triggers import tick
    client,user=account();item=entry(client,plan({'kind':'text','text':'Explicit input'},node('ai','Summarize'),node('save_note','Must not be written')))
    url,run,_=start(client,item);run=advance(client,url,advance(client,url,run));child=run['value']['steps'][1]['task_id']
    monkeypatch.setattr('server.worker.respond',lambda *args,**kwargs:raw);execute(child)
    assert client.get('/api/tasks/'+child).json()['state']=='completed'
    tick();failed=client.get(url).json()[0]
    assert failed['state']=='failed' and 'Ergebnisformat' in failed['value']['steps'][1]['error']
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Must not be written'").fetchone()
    other=entry(client,plan({'kind':'text','text':'Still works'},node('notify')));other_url,_,_=start(client,other)
    tick();tick();assert client.get(other_url).json()[0]['state']=='completed'


def test_decoded_unicode_budget_does_not_reject_valid_ascii_escaped_json():
    from server.code_block_runtime import ai_result
    text='ä'*60000
    assert ai_result(json.dumps({'text':text},ensure_ascii=True),False)['text']==text


@pytest.mark.parametrize('newline',['\n','\r\n'])
def test_valid_multiline_fence_preserves_typed_answer(newline):
    from server.code_block_runtime import ai_result
    raw=newline.join(['```json','{"text":"ok","matched":false}','```'])
    assert ai_result(raw,True)=={'text':'ok','matched':False,'result':'ok'}
