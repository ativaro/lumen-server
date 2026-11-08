"""The model can request consent but cannot approve it or receive credentials."""
import json
from uuid import uuid4

import pytest
from test_vault_catalogue import setup, SECRET
from test_native_tools import running
from server import assistant_tools, vault_catalogue

pytestmark = pytest.mark.usefixtures('vault_storage')

@pytest.fixture(autouse=True)
def isolation(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE', str(tmp_path/'key'))
    monkeypatch.setattr(vault_catalogue.service_access,'resolve',lambda parsed:'192.168.120.30')


def propose(client, user, entry, connection_id=None):
    from server import vault_mcp
    return vault_mcp.propose(user, uuid4(), entry['id'], 'Lumen synthetic MCP', '/mcp', 'Connect the saved service', connection_id)


def test_task_tools_expose_proposal_and_status_but_no_secret_or_approval(monkeypatch):
    client,user,_,entry=setup(monkeypatch);task=running(client,user)
    names={r['name'] for r in assistant_tools.catalogue(task)}
    assert {'lumen_vault_mcp_propose','lumen_vault_mcp_status'}<=names
    assert not any('approve' in n for n in names)
    result=assistant_tools.invoke(task,'lumen_vault_mcp_propose',dict(entry_id=entry['id'],title='Lumen service',path='/mcp',reason='Use service'),uuid4())
    assert result['state']=='pending' and SECRET not in json.dumps(result)
