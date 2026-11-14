"""Explicit private Code/routine grants never export the service credential."""
from uuid import uuid4

from test_rust_mcp_watch import peer as peer, configured, vault_connection
from test_rust_api import rust_server as rust_server, auth

import pytest
from fastapi import HTTPException

from database import connection
from server.code_native_turns import CodeTask  # MANUAL
from task_oracle import submit
from database import DataOwner
from test_remote_mcp import isolated as isolated, setup, save, HEADER, URL
from test_native_tools import running


def code_task(client, user, entry, mode='build'):
    with connection(user['id']) as db:
        db.execute('INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',
                   (entry['id'], user['id'], 'a'*40))
        job = submit(CodeTask(prompt='Use the explicitly delegated service', idempotency_key='code-native:'+entry['id']+':'+uuid4().hex,
                             data_owner=DataOwner(user['id'])), {'id':user['id']}, transaction=db, native_code=True)
        db.execute('SELECT lumen_bind_code_native_turn(%s,%s,%s,%s,NULL,NULL,%s)',
                   (job['id'], entry['id'], mode, 'ses_'+uuid4().hex, client.headers['X-Lumen-CSRF']))
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '5 minutes' WHERE id=%s RETURNING *",
                          (job['id'],)).fetchone()


def grant(client, saved, area, ids, consent=True):
    return client.put('/api/services/mcp/'+saved['id']+'/'+area,
                      json=dict(revision=saved['revision'], ids=ids, allow_tools=consent))




@pytest.mark.parametrize('blocked',['foreign','archived','kind','no_consent','duplicate'])
def test_code_delegation_rejects_wrong_owner_or_implicit_scope(blocked):
    client,_,body=setup();saved=save(client,body);other,_=setup()[:2]
    entry=(other if blocked=='foreign' else client).post('/api/code-library',json=dict(kind='tool' if blocked=='kind' else 'code',title='Selection')).json()
    if blocked=='archived':
        with connection() as db:db.execute('UPDATE code_library SET archived=true WHERE id=%s',(entry['id'],))
    ids=[entry['id']]*(2 if blocked=='duplicate' else 1)
    assert grant(client,saved,'code',ids,blocked!='no_consent').status_code in (400,403,404,409)










