import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
from code_plans import node,plan
from database import connection
from native_worker import running_task
import tool_dispatch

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


def test_a_run_checks_a_saved_automation_as_a_paired_program_does():
    """One catalogue: what `lumen_server_code_preview` answers a program, every run reads with `lumen_code_preview`."""
    client,user=account();run=running_task(user,tools_enabled=True)
    value=json.dumps(plan({'kind':'text','text':'Only a test'},node('save_note','Checked note')))
    item=tool_dispatch.invoke(run,'lumen_code_prepare',dict(title='Checked draft',plan=value))
    answer=tool_dispatch.invoke(run,'lumen_code_preview',dict(entry_id=item['id'],revision=item['revision']))
    assert answer['writes'] is False and len(answer['labels'])==2,answer
    with pytest.raises(HTTPException):
        tool_dispatch.invoke(run,'lumen_code_preview',dict(entry_id=item['id'],revision=item['revision']+1))
    _,stranger=account()
    with pytest.raises(HTTPException):
        tool_dispatch.invoke(running_task(stranger,tools_enabled=True),'lumen_code_preview',dict(entry_id=item['id'],revision=item['revision']))
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM code_block_runs').fetchone()['n']==0
        assert not db.execute("SELECT 1 FROM documents WHERE title='Checked note'").fetchone()
    # And why one cannot be used: a block that is not set up yet, a source that is not hers to read.
    gone=dict(id=str(uuid4()),kind='file',revision=1,mode='reference')
    for block,why in ((node('read_file'),'Bitte alle Bausteine und Ziele einrichten.'),(node('read_file',gone),'Die Projektquelle ist nicht mehr verfügbar.')):
        value=json.dumps(plan({'kind':'text','text':'Only a test'},block,node('save_note','Checked note')))
        item=tool_dispatch.invoke(run,'lumen_code_prepare',dict(title='Unready draft',plan=value))
        with pytest.raises(HTTPException) as refused:
            tool_dispatch.invoke(run,'lumen_code_preview',dict(entry_id=item['id'],revision=item['revision']))
        assert (refused.value.status_code<500,refused.value.detail)==(True,why)
