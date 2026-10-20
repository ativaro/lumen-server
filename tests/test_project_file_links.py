"""Live project links follow a visible family; their stored anchors remain exact."""
from uuid import uuid4

import pytest
from server.db import connection
from server.files import immutable_file
from test_auth import account
from test_project_collections import create


@pytest.fixture
def file_project(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    return owner, user, create(owner)


def upload(owner, user, content, replaces=None, *, name='Source.txt', folder=None, workspace=None):
    data = {'workspace': str(workspace or user['workspace_id'])}
    if replaces:
        data['replaces'] = replaces
    if folder:
        data['folder'] = folder
    response = owner.post('/api/files', data=data, files={'file': (name, content, 'text/plain')})
    assert response.status_code == 200, response.text
    return response.json()


def detail(client, project):
    response = client.get('/api/project-collections/' + project['id'])
    assert response.status_code == 200, response.text
    return response.json()


def change_link(client, project, identity, *, kind='file', remove=False):
    current = detail(client, project)['project']
    response = client.request('DELETE' if remove else 'POST',
                              '/api/project-collections/' + project['id'] + '/links',
                              json={'revision': current['revision'], 'kind': kind, 'resource_id': identity})
    assert response.status_code == 200, response.text
    return response.json()


def source_page(client, project, offset=0):
    response = client.get('/api/project-collections/' + project['id'] + '/question-sources',
                          params={'offset': offset})
    assert response.status_code == 200, response.text
    return response.json()


def test_live_link_and_inventory_follow_v2_and_v3_without_rewriting_v1_anchor(file_project):
    owner, user, project = file_project
    first = upload(owner, user, b'Original v1')
    change_link(owner, project, first['id'])
    saved = detail(owner, project)['links'][0]
    current = first
    for version in (2, 3):
        current = upload(owner, user, f'Current v{version}'.encode(), current['id'])
        link = detail(owner, project)['links'][0]
        assert link['resource_id'] == first['id'] and link['created'] == saved['created']
        assert link['available'] and link['resource']['id'] == current['id']
        assert link['resource']['revision'] == version
        sources = source_page(owner, project)['items']
        assert [(row['id'], row['revision']) for row in sources if row['eligible']] == [(current['id'], version)]
        planning = owner.get('/api/projects/' + project['id'])
        assert planning.status_code == 200, planning.text
        assert [row['id'] for row in planning.json()['files']] == [current['id']]


def test_relinking_current_version_does_not_create_another_family_anchor(file_project):
    owner, user, project = file_project
    first = upload(owner, user, b'v1')
    change_link(owner, project, first['id'])
    second = upload(owner, user, b'v2', first['id'])
    change_link(owner, project, second['id'])
    links = detail(owner, project)['links']
    assert len(links) == 1 and links[0]['resource_id'] == first['id']
    assert links[0]['resource']['id'] == second['id']
    with connection() as db:
        rows = db.execute("SELECT resource_id FROM project_collection_links WHERE project_id=%s AND kind='file'",
                          (project['id'],)).fetchall()
    assert [str(row['resource_id']) for row in rows] == [first['id']]


def test_new_version_may_use_another_storage_target(file_project, monkeypatch, tmp_path):
    from test_storage import configure
    owner, user, project = file_project
    first = upload(owner, user, b'Original destination')
    change_link(owner, project, first['id'])
    destination = configure(owner, user, monkeypatch, tmp_path, 'filesystem')
    owner.put('/api/storage/classes/data', json={'target_id': destination}).raise_for_status()
    second = upload(owner, user, b'New destination', first['id'])
    assert second['family'] == first['family'] and second['storage_target'] != first['storage_target']
    link = detail(owner, project)['links'][0]
    assert link['available'] and link['resource_id'] == first['id'] and link['resource']['id'] == second['id']
    assert owner.get('/api/files/' + first['id'] + '/content').content == b'Original destination'
    assert owner.get('/api/files/' + second['id'] + '/content').content == b'New destination'


def test_family_match_does_not_cross_workspace_even_when_both_are_readable(file_project):
    from test_project_collections import legacy_storage
    owner, user, project = file_project
    first = upload(owner, user, b'Original scope')
    change_link(owner, project, first['id'])
    second = upload(owner, user, b'Another scope', first['id'])
    _, person = account()
    other_scope = legacy_storage(user, person)
    with connection() as db:
        db.execute('UPDATE files SET workspace_id=%s WHERE id=%s', (other_scope['id'], second['id']))
    assert owner.get('/api/files/' + second['id'] + '/content').content == b'Another scope'
    link = detail(owner, project)['links'][0]
    assert not link['available'] and link['resource'] is None
    assert not any(row['id'] == second['id'] and row['eligible'] for row in source_page(owner, project)['items'])


def test_legacy_duplicate_anchors_remain_individually_removable(file_project):
    owner, user, project = file_project
    first = upload(owner, user, b'v1')
    change_link(owner, project, first['id'])
    second = upload(owner, user, b'v2', first['id'])
    with connection() as db:
        db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'file',%s)",
                   (project['id'], second['id']))
    assert len(detail(owner, project)['links']) == 2
    assert [row['id'] for row in source_page(owner, project)['items']] == [second['id']]
    change_link(owner, project, first['id'], remove=True)
    links = detail(owner, project)['links']
    assert len(links) == 1 and links[0]['resource_id'] == second['id'] and links[0]['available']
    change_link(owner, project, second['id'], remove=True)
    assert detail(owner, project)['links'] == [] and source_page(owner, project)['items'] == []
    assert owner.get('/api/files/' + first['id'] + '/content').content == b'v1'
    assert owner.get('/api/files/' + second['id'] + '/content').content == b'v2'


def test_source_paging_deduplicates_resolved_versions_and_folder_before_limit(file_project):
    owner, user, project = file_project
    response = owner.post('/api/file-folders', params={'workspace': str(user['workspace_id'])}, json={'name': 'Sources'})
    assert response.status_code == 200, response.text
    folder = response.json()
    first = upload(owner, user, b'v1', folder=folder['id'])
    change_link(owner, project, first['id'])
    second = upload(owner, user, b'v2', first['id'], folder=folder['id'])
    change_link(owner, project, folder['id'], kind='folder')
    others = [immutable_file(uuid4(), user['workspace_id'], user, f'Item-{index:02}.txt', b'x', 'text/plain')
              for index in range(50)]
    with connection() as db:
        for identity in [second['id'], *(row['id'] for row in others)]:
            db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'file',%s)",
                       (project['id'], identity))
    first_page = source_page(owner, project)
    assert len(first_page['items']) == 50 and first_page['next_offset'] == 50
    last_page = source_page(owner, project, first_page['next_offset'])
    assert len(last_page['items']) == 1 and last_page['next_offset'] is None
    expected = {second['id'], *(str(row['id']) for row in others)}
    rows = first_page['items'] + last_page['items']
    assert len(rows) == len({row['id'] for row in rows}) == 51
    assert {row['id'] for row in rows} == expected and all(row['eligible'] for row in rows)
    planning = owner.get('/api/projects/' + project['id']).json()['files']
    assert len(planning) == 51 and {row['id'] for row in planning} == expected


def test_missing_later_version_anchor_fails_closed_even_when_family_head_exists(file_project):
    owner, user, project = file_project
    first = upload(owner, user, b'v1')
    second = upload(owner, user, b'v2', first['id'])
    change_link(owner, project, second['id'])
    third = upload(owner, user, b'v3', second['id'])
    # Synthetic missing metadata, not a claim that normal GC deletes linked versions.
    with connection() as db:
        db.execute('DELETE FROM files WHERE id=%s', (second['id'],))
        assert not db.execute('SELECT 1 FROM files WHERE id=%s', (second['id'],)).fetchone()
    link = detail(owner, project)['links'][0]
    assert link['resource_id'] == second['id'] and not link['available'] and link['resource'] is None
    assert not any(row['id'] == third['id'] and row['eligible'] for row in source_page(owner, project)['items'])
    assert owner.get('/api/files/' + third['id'] + '/content').content == b'v3'
    denied = owner.post('/api/project-collections/' + project['id'] + '/source-preview',
                        json={'id': third['id'], 'kind': 'file', 'revision': 3})
    assert denied.status_code in (403, 404, 409), denied.text
    change_link(owner, project, second['id'], remove=True)
    assert detail(owner, project)['links'] == []


def test_same_name_new_family_does_not_replace_trashed_project_source(file_project):
    owner, user, project = file_project
    first = upload(owner, user, b'Original family')
    change_link(owner, project, first['id'])
    response = owner.patch('/api/files/' + first['id'],
                           json={'revision': first['revision'], 'name': first['name'], 'folder_id': None, 'trashed': True})
    assert response.status_code == 200, response.text
    replacement = upload(owner, user, b'Different family with same name')
    assert replacement['family'] != first['family']
    link = detail(owner, project)['links'][0]
    assert not link['available'] and link['resource'] is None and link['resource_id'] == first['id']
    assert not any(row['id'] == replacement['id'] for row in source_page(owner, project)['items'])
    change_link(owner, project, first['id'], remove=True)
    assert owner.get('/api/files/' + replacement['id'] + '/content').content == b'Different family with same name'
