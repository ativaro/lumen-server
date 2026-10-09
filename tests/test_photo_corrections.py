from test_auth import account
from test_photos import upload, png
from test_photo_discover import result, run
from server import photo_analysis


def test_caption_rating_revision_scope_and_file_versions(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    other, _ = account()
    photo = upload(owner, user['workspace_id'])
    url = '/api/photos/' + photo['id'] + '/labels'
    initial = owner.get(url).json()
    assert initial['revision'] == 0
    body = {'caption': 'Unser Ausflug zum Bergsee', 'rating': 4, 'revision': 0}
    saved = owner.put(url, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()['updated'] and saved.json()['revision'] == 1
    assert owner.put(url, json=body).status_code == 409
    assert owner.put(url, json={**body, 'rating': 6}).status_code == 422
    assert other.get(url).status_code == 404
    assert other.put(url, json=body).status_code == 404
    response = owner.get('/api/photos', params={'workspace': str(user['workspace_id']), 'q': 'Bergsee'})
    assert [p['id'] for p in response.json()['items']] == [photo['id']]
    version = upload(owner, user['workspace_id'], photo['name'], data=png(20), replaces=photo['id'])
    assert owner.get('/api/photos/' + version['id'] + '/labels').json()['caption'] == body['caption']
    assert owner.get(url).status_code == 404


def test_hidden_faces_leave_people_search_and_matching_but_can_be_restored(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setattr(photo_analysis, 'ready', lambda: True)
    monkeypatch.setattr(photo_analysis, 'process', lambda *args: result())
    owner, user = account()
    other, _ = account()
    photo = upload(owner, user['workspace_id'])
    run(owner, photo)
    annotation = owner.get('/api/photos/discover/photo/' + photo['id']).json()
    face = annotation['faces'][0]
    url = '/api/photos/discover/faces/' + face['id'] + '/visibility'
    body = {'previous_person': face['person_id'], 'revision': face['revision'], 'hidden': True}
    assert other.put(url, json=body).status_code == 404
    assert owner.put(url, json=body).status_code == 200
    assert owner.put(url, json=body).status_code == 409
    params = {'workspace': str(user['workspace_id'])}
    assert owner.get('/api/photos/discover/people', params=params).json()['items'] == []
    assert owner.get('/api/photos', params={**params, 'person': face['person_id']}).json()['items'] == []
    second = upload(owner, user['workspace_id'], 'Second.png')
    run(owner, second)
    person = owner.get('/api/photos/discover/people', params=params).json()['items'][0]
    assert person['id'] != face['person_id']
    hidden = owner.get('/api/photos/discover/photo/' + photo['id']).json()['faces'][0]
    assert hidden['hidden']
    assert owner.put(url, json={**body, 'revision': hidden['revision'], 'hidden': False}).status_code == 200
    assert len(owner.get('/api/photos/discover/people', params=params).json()['items']) == 2
    # A reader can view shared captions but cannot write them or hide detections.
    reader, person = account()
    workspace = owner.post('/api/workspaces', json={'title': 'Shared'}).json()['id']
    owner.post('/api/workspaces/' + workspace + '/members', json={'email': person['email'], 'role': 'reader'}).raise_for_status()
    shared = upload(owner, workspace)
    assert reader.put('/api/photos/' + shared['id'] + '/labels', json={'caption': '', 'rating': 0, 'revision': 0}).status_code == 403
