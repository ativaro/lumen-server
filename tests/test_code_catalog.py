import json
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from server.db import connection
from test_auth import account
from test_code_block_v3 import node, plan

pytestmark = pytest.mark.usefixtures('isolated_database')


def test_ui_catalogue_is_the_same_declarative_contract_as_model_tools():
    from server.code_blocks import capabilities
    from server.code_block_proposals import prompt
    client, _ = account()
    value = client.get('/api/code-library/capabilities')
    assert value.status_code == 200, value.text
    catalog = value.json()
    assert catalog == capabilities()
    assert catalog['triggers']['file'] == {'kind': 'file'}
    assert catalog['source_config_examples']['file'] == {'kind': 'file', 'ref': None}
    assert catalog['source_config_examples']['project']['revision'] == 0
    for kind in ('read_file', 'filter_text', 'ai', 'ai_check', 'choose', 'for_each',
                 'delay', 'approval', 'save_file', 'save_note', 'create_task', 'project_note', 'notify'):
        assert catalog['kinds'][kind]['description']
        assert kind in catalog['config_examples']
    assert json.dumps(catalog['kinds'], ensure_ascii=False, separators=(',', ':')) in prompt('A user-chosen goal')
    assert client.get('/api/code-library').json()['items'] == []


def routine():
    clock = dict(kind='weekly', time='08:30', date='2030-01-01', days=[0, 1, 2, 3, 4],
                 month_day=1, minutes=60)
    flow = plan(dict(kind='text', text='Explicit input', trigger=dict(kind='clock', clock=clock)), node('notify'))
    return dict(kind='automation', title='Morning routine',
                definition=dict(editor='routine', flow=json.dumps(flow)))


def edit_body(entry, **changes):
    return {**{k: entry[k] for k in ('kind', 'title', 'description', 'definition', 'project_id', 'revision')}, **changes}


def test_routine_roundtrip_starts_inactive_and_reuses_existing_test_activation_and_restore():
    from server.code_block_triggers import tick

    client, _ = account()
    created = client.post('/api/code-library', json=routine())
    assert created.status_code == 200, created.text
    entry = created.json()
    url = '/api/code-library/' + entry['id']
    loaded = client.get(url).json()
    assert loaded['definition']['editor'] == loaded['editor'] == 'routine'
    trigger = client.get(url + '/block-trigger').json()
    assert not trigger['enabled'] and not trigger['test_run_id']
    activate = dict(revision=entry['revision'], trigger_revision=trigger['revision'], enabled=True)
    assert client.patch(url + '/block-trigger', json=activate).status_code == 409
    run = client.post(url + '/block-runs', json=dict(revision=entry['revision'], testing=True,
                                                   idempotency_key=uuid4().hex))
    assert run.status_code == 200, run.text
    tick()
    tick()
    assert client.get(url + '/block-runs').json()[0]['state'] == 'completed'
    trigger = client.get(url + '/block-trigger').json()
    assert client.patch(url + '/block-trigger', json={**activate, 'trigger_revision': trigger['revision']}).status_code == 200
    for archived in (True, False):
        result = client.put(url, json=edit_body(entry, archived=archived))
        assert result.status_code == 200, result.text
        entry = result.json()
        assert entry['id'] == loaded['id'] and entry['definition'] == loaded['definition']
        assert not client.get(url + '/block-trigger').json()['enabled']
    assert client.put(url, json=edit_body(loaded, title='Stale')).status_code == 409
    other, _ = account()
    assert other.get(url).status_code == 404


@pytest.mark.parametrize('change', [
    {'editor': 'unknown'},
    {'editor': 'routine', 'flow': json.dumps(plan(None, node('condition', {'field': 'text', 'op': 'exists', 'value': True}), node('notify')))},
    {'editor': 'routine', 'flow': json.dumps({'version': 2, 'nodes': [node('manual'), node('notify')]})},
])
def test_routine_marker_does_not_accept_other_editors_or_non_linear_and_legacy_plans(change):
    client, _ = account()
    value = routine()
    value['definition'].update(change)
    assert client.post('/api/code-library', json=value).status_code == 422


def test_editor_filter_is_applied_before_server_pagination():
    client, user = account()
    linear = routine()['definition']
    automated = {'flow': json.dumps(plan({'kind': 'text', 'text': 'Automation'}, node('notify')))}
    old = {'flow': json.dumps({'version': 1, 'steps': []})}
    with connection(user['id']) as db:
        for title, count, value, kind in [('Routine', 108, linear, 'automation'), ('Automation', 109, automated, 'automation'),
                                          ('Saved app', 3, {'runtime':'native','code_entry':str(uuid4()),'code_revision':'1','code_sha256':'a'*64}, 'app')]:
            db.execute("INSERT INTO code_library(owner_id,kind,title,definition,favorite) SELECT %s,%s,%s||n,%s,n%%2=0 FROM generate_series(1,%s) n",
                       (user['id'], kind, title, Jsonb(value), count))
        db.execute("INSERT INTO code_library(owner_id,kind,title,definition) VALUES(%s,'automation','Old routine',%s)",
                   (user['id'], Jsonb(old)))

    def pages(query):
        rows = []
        offset = 0
        while offset is not None:
            response = client.get('/api/code-library?' + query + '&sort=name&offset=' + str(offset))
            assert response.status_code == 200, response.text
            page = response.json()
            rows += page['items']
            offset = page['next']
        return rows

    rows = pages('kind=automation&editor=routine')
    assert len(rows) == 109 and all(row['editor'] == 'routine' and not row['definition'] for row in rows)
    assert len({row['id'] for row in rows}) == 109
    assert len(pages('kind=automation&editor=automation')) == 109
    assert len(pages('')) == 221
    assert len(pages('kind=app')) == 3
    assert len(pages('kind=automation&editor=routine&favorite=true')) == 54
    assert client.get('/api/code-library?editor=unknown').status_code == 422
    assert client.get('/api/code-library?kind=tool&editor=routine').status_code == 422
    other, _ = account()
    assert other.get('/api/code-library?editor=routine').json()['items'] == []


def test_apps_require_reviewed_native_project_publication():
    client,_=account()
    for definition in ({'html':'<p>Old app</p>'},{'runtime':'native','code_entry':str(uuid4()),'code_revision':'1','code_sha256':'a'*64}):
        value=dict(kind='app',title='Unreviewed app',description='',definition=definition)
        assert client.post('/api/code-library',json=value).status_code==422
        assert client.post('/api/code-library/import',json={'format':'lumen-tool/1',**value}).status_code==422
    assert client.get('/api/code-library').json()['items']==[]


def test_goal_catalogue_recommends_routines_and_rejects_new_apps():
    client, _ = account()
    value = dict(kind='routine', title='Morning', prompt='Summarize selected text', reason='Repeatable steps', checks=['Summary appears'])
    task = client.post('/api/code-library/creation-plan', json={'goal': 'A morning routine', 'idempotency_key': uuid4().hex}).json()
    assert 'tool|routine|automation|code' in task['prompt']
    for answer, status in ((value, 200), ({**value, 'kind': 'app'}, 422)):
        with connection() as db:
            db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", (json.dumps(answer), task['id']))
        response = client.get('/api/code-library/creation-plan/' + task['id'])
        assert response.status_code == status and (status != 200 or response.json() == value)
