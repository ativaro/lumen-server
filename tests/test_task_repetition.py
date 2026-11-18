from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
import pytest
from test_auth import account
from test_projects import collection, create, save
from test_project_automation import schedule, due

@pytest.mark.parametrize('kind', ['analysis', 'research'])
def test_repeat_existing_task_preserves_kind_and_pauses_on_edit(isolated_database, kind):
    client, user = account(); space = collection(client)['id']
    initiative = create(client, space, space, 'Initiative')
    item = create(client, space, initiative['id'], 'Existing task', kind)
    item = save(client, space, item, goal='Use the selected material.', interval_minutes=60).json()
    state = schedule(client, space, item)
    assert client.get(f'/api/projects/{space}').json()['items'][-1]['automation']['enabled']
    due(item['id'])
    runs = client.get(f'/api/projects/{space}/items/{item["id"]}/runs').json()
    assert len(runs) == 1
    run = client.get('/api/tasks/' + runs[0]['id']).json()
    assert run['project_item_id'] == item['id']
    assert ('Recherchiere' in run['prompt']) == (kind == 'research')
    schedule(client, space, item, version=state['revision'] - 1, expected=409)
    client.post('/api/tasks/' + runs[0]['id'] + '/cancel', json={})
    updated = save(client, space, item, goal='Changed goal')
    assert updated.status_code == 200, updated.text
    overview = client.get(f'/api/projects/{space}').json()['items'][-1]
    assert overview['id'] == item['id'] and overview['kind'] == kind
    assert not overview['automation']['enabled']
