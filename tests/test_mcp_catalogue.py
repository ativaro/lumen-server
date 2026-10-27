"""Large catalogues stay readable; complete schemas retain current device access."""
import json
import pytest
from server import assistant_tools, content, devices, mcp


@pytest.fixture
def catalogue(monkeypatch):
    rows=[dict(name=f'lumen_test_{i}',description='Read the selected source. '+'Detail. '*400,
               inputSchema={'type':'object','properties':{'id':{'type':'string'}},'required':['id']},writes=False)
          for i in range(120)]
    monkeypatch.setattr(assistant_tools,'catalogue',lambda task:rows)
    monkeypatch.setattr(devices,'require',lambda user,capability:None)
    monkeypatch.setattr(content,'personal_owner',lambda user:user['id'])
    token=mcp.caller.set({'id':'00000000-0000-0000-0000-000000000001','device_id':'test'})
    yield rows
    mcp.caller.reset(token)


def test_large_overview_does_not_need_sdk_truncation(catalogue):
    overview=mcp.lumen_server_tools()
    assert len(overview)==120
    assert len(json.dumps(overview,indent=2).encode())<30000
    assert all('inputSchema' not in row and row['description']=='Read the selected source' for row in overview)
    assert catalogue[0]['inputSchema']['required']==['id']


def test_exact_names_return_complete_schemas_and_recheck_current_catalogue(catalogue):
    requested=['lumen_test_3','lumen_test_2','lumen_forbidden','lumen_test_2']
    assert mcp.lumen_server_tools(requested)==[catalogue[2],catalogue[3]]
    catalogue.pop(3)
    assert mcp.lumen_server_tools(requested)==[catalogue[2]]
    assert mcp.lumen_server_tools([])==[]


@pytest.mark.parametrize('names',[[f'lumen_test_{i}' for i in range(9)],['x'*101]])
def test_schema_request_is_bounded(catalogue,names):
    with pytest.raises(ValueError):mcp.lumen_server_tools(names)
