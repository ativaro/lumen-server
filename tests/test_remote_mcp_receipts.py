"""Native receipt creation followed by scoped reads from the current worker."""
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from server import remote_mcp_receipts as receipts, assistant_tools
from server.db import connection
from test_native_tools import running
from test_rust_mcp_watch import peer as peer, configured
from test_rust_api import rust_server as rust_server

@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def prepared(peer, rust_server, monkeypatch):
    owner,user,_,service=configured(peer)
    task=running(owner,user)
    monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL',str(rust_server.base_url).rstrip('/'))
    from server.mcp_gateway import ticket
    token=ticket(task,service,'remote-mcp')
    reply=rust_server.post('/api/internal/remote-mcp/'+service['id'],headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'},json=dict(jsonrpc='2.0',id=7,method='tools/call',params=dict(name='read_state',arguments={'limit':2})))
    assert reply.status_code==200,reply.text
    with connection(user['id']) as db:
        row=db.execute('SELECT * FROM assistant_tool_calls WHERE task_id=%s',(task['id'],)).fetchone()
    return owner,user,task,service,row


def test_native_result_is_encrypted_and_conversation_read_never_copies_plaintext(peer,rust_server,monkeypatch):
    owner,user,task,service,row=prepared(peer,rust_server,monkeypatch)
    assert row['state']=='completed' and row['arguments']=={}
    assert 'Read synthetic state' not in json.dumps(row['result'])
    assert 'content_cipher' not in receipts.public_receipt(row)
    with connection(user['id']) as db:
        value=receipts.result(db,task,row)
    assert value['untrusted_source'] and value['content']['structuredContent']=={'count':2}
    result=assistant_tools.execute(task,'lumen_conversation_read',dict(view='call',id=str(row['id'])),uuid4(),lambda:None)
    assert 'Read synthetic state' in result['text']
    with connection(user['id']) as db:
        rows=db.execute('SELECT result FROM assistant_tool_calls WHERE task_id=%s',(task['id'],)).fetchall()
        assert len(rows)==2 and all('Read synthetic state' not in json.dumps(r['result']) for r in rows)
    owner.delete('/api/services/'+service['id']).raise_for_status()
    with connection(user['id']) as db,pytest.raises(HTTPException):
        assistant_tools.validate_reads(db,task,[task['id']])


@pytest.mark.parametrize('loss',['generation','user','device','finished'])
def test_native_receipt_decryption_rechecks_current_authority(peer,rust_server,monkeypatch,loss):
    owner,user,task,_,row=prepared(peer,rust_server,monkeypatch)
    with connection() as db:
        if loss=='generation':
            db.execute('UPDATE tasks SET generation=generation+1 WHERE id=%s',(task['id'],))
        elif loss=='user':
            task={**task,'actor_id':uuid4()}
        elif loss=='finished':
            db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
        else:
            device=owner.post('/api/devices',json=dict(name='Receipt fixture',capabilities=['tasks','services'])).json()
            db.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s',(device['id'],task['id']))
            task={**task,'tool_device_id':device['id']}
            db.execute('UPDATE devices SET revoked=true WHERE id=%s',(device['id'],))
    with connection(user['id']) as db,pytest.raises(HTTPException):
        receipts.result(db,task,row)
