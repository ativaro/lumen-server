import json
from uuid import UUID,uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
from test_code_block_v3 import node,plan
from database import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_paired_mcp_wrappers_share_discovery_drafts_test_and_control():
    import paired_mcp as mcp
    client,user=account();device=client.post('/api/devices',json={'name':'Paired Code','capabilities':['tasks','notes']}).json()
    token=mcp.caller.set({**user,'device_id':UUID(device['id'])})
    try:
        assert mcp.lumen_server_code_list()['capabilities']['version']==3
        value=json.dumps(plan({'kind':'text','text':'Only a test'},node('save_note','Paired note')));request=str(uuid4())
        item=mcp.lumen_server_code_prepare('Paired draft',value,request)
        assert mcp.lumen_server_code_prepare('Paired draft',value,request)['id']==item['id']
        assert mcp.lumen_server_code_preview(item['id'],item['revision'])['writes'] is False
        run=mcp.lumen_server_code_start(item['id'],item['revision'],str(uuid4()),True)
        paused=mcp.lumen_server_code_control(item['id'],run['id'],run['revision'],'pause');assert paused['state']=='paused'
        with pytest.raises(HTTPException):mcp.lumen_server_code_control(item['id'],run['id'],paused['revision'],'approve')
        stopped=mcp.lumen_server_code_control(item['id'],run['id'],paused['revision'],'cancel');assert stopped['state']=='cancelled'
        with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Paired note'").fetchone()
    finally:mcp.caller.reset(token)
