import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
from code_plans import node,plan
from database import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_paired_mcp_wrappers_share_discovery_drafts_and_leave_starting_to_the_person():
    import paired_mcp as mcp
    client,user=account();device=client.post('/api/devices',json={'name':'Paired Code','capabilities':['tasks','notes']}).json()
    token=mcp.caller.set(mcp.token_user(device['token']))
    try:
        assert mcp.lumen_server_code_list()['capabilities']['version']==3
        value=json.dumps(plan({'kind':'text','text':'Only a test'},node('save_note','Paired note')));request=str(uuid4())
        # A draft is a preparation: saved paused, it waits for her and stays on this access.
        item=mcp.lumen_server_code_prepare('Paired draft',value,request)
        assert mcp.lumen_server_code_prepare('Paired draft',value,request)['id']==item['id']
        assert mcp.lumen_server_code_preview(item['id'],item['revision'])['writes'] is False
        # Starting and steering it run what it does, and nobody watches this access: refused with the way out, nothing started.
        mcp.unwatched(mcp.lumen_server_code_start,item['id'],item['revision'],str(uuid4()),True)
        mcp.unwatched(mcp.lumen_server_code_control,item['id'],str(uuid4()),1,'pause')
        with connection(user['id']) as db:
            assert not db.execute("SELECT 1 FROM documents WHERE title='Paired note'").fetchone()
            assert db.execute("SELECT count(*) n FROM code_block_runs WHERE entry_id=%s",(item['id'],)).fetchone()['n']==0
    finally:mcp.caller.reset(token)
