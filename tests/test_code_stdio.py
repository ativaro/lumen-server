"""Actual SDK -> SSH -> stdio, with synthetic keys and explicitly selected programs."""
import json
import sys
from unittest.mock import patch
from uuid import uuid4

import anyio
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2
import pytest

from server import code_stdio, native_tools
from server.code_runner import Projects
from test_code_external_execution import ssh_target


def configured(repo):
    import os
    from pathlib import Path
    config = Path(os.environ['LUMEN_CODE_SSH_TARGETS'])
    value = json.loads(config.read_text())
    program = repo.root.parents[1] / 'mcp_server.py'
    program.write_text('''import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
async def tools(ctx, params):
    return types.ListToolsResult(tools=[types.Tool(name='echo',inputSchema={'type':'object'})])
async def call(ctx, params):
    return types.CallToolResult(content=[types.TextContent(type='text',text=params.arguments['text'])])
async def main():
    s=Server('synthetic',on_list_tools=tools,on_call_tool=call)
    async with stdio_server() as (r,w):await s.run(r,w,s.create_initialization_options())
anyio.run(main)
''')
    value['builder']['mcp'] = {'echo':dict(title='Synthetic echo',command=[sys.executable,str(program)])}
    config.write_text(json.dumps(value))
    (repo.root/'.ready').touch()
    (repo.root/'.mode').write_text('build')
    projects=Projects(repo.root.parents[1])
    return projects


def test_stdio_requires_explicit_selection_and_closes_when_revoked(ssh_target):
    repo=ssh_target
    projects=configured(repo)
    assert code_stdio.configuration(repo)[0]['names']==[]
    with pytest.raises(ValueError):
        projects.stdio.call(repo,str(uuid4()),'echo',code_stdio.configuration(repo)[0]['fingerprint'],'tools/list',{})
    projects.execution(repo,'builder',['echo'])
    config=code_stdio.configuration(repo)[0]
    binding=str(uuid4())
    try:
        tools=projects.stdio.call(repo,binding,'echo',config['fingerprint'],'tools/list',{})
        assert tools['tools'][0]['name']=='echo'
        value=projects.stdio.call(repo,binding,'echo',config['fingerprint'],'tools/call',{'name':'echo','arguments':{'text':'synthetic result'}})
        assert value['content'][0]['text']=='synthetic result'
        projects.execution(repo,'builder',[])
        assert not projects.stdio.items
        with pytest.raises(ValueError):projects.stdio.call(repo,binding,'echo',config['fingerprint'],'tools/list',{})
    finally:projects.stdio.close(repo.root)


def test_native_http_sdk_relays_the_selected_ssh_stdio_and_cleans_up(ssh_target):
    repo=ssh_target;projects=configured(repo);projects.execution(repo,'builder',['echo'])
    def runtime(task,method,path,body=None):
        if path=='stdio':return code_stdio.configuration(repo)[0]
        binding=path.split('/')[1]
        if method=='DELETE':projects.stdio.close(repo.root,binding);return {}
        name=path.split('/')[2]
        if name=='keepalive':
            projects.stdio.current(repo,body['fingerprint']);return code_stdio.configuration(repo)[0]
        return projects.stdio.call(repo,binding,name,body['fingerprint'],body['method'],body['params'])
    async def invoke(entry):
        async with httpx2.AsyncClient(headers=entry['headers']) as http:
            async with streamable_http_client(entry['url'],http_client=http) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    assert (await session.list_tools()).tools[0].name=='echo'
                    value=await session.call_tool('echo',{'text':'through bound SDK'})
                    assert value.content[0].text=='through bound SDK'
    with patch('server.remote_mcp.configuration',return_value=dict(entries={},refs=[],ports=[])),\
         patch('server.remote_mcp.check'),patch('server.code_native_tools.runtime',side_effect=runtime):
        with native_tools.binding({'_code_project':True,'_code_mode':'build'},lambda:None) as native:
            anyio.run(invoke,native['remote_mcp']['s_echo'])
    assert not projects.stdio.items
