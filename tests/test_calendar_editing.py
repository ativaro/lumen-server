from uuid import uuid4

from test_auth import account
from test_calendar_sharing import event_body


def test_exact_edit_retry_is_safe_and_undo_respects_a_newer_revision():
    owner, _ = account()
    stranger, _ = account()
    calendar = owner.post('/api/calendar/local', json=dict(id=str(uuid4()), title='Synthetic editing')).json()
    path = '/api/calendar/local/' + calendar['id'] + '/events'
    original = event_body()
    assert owner.post(path, json=original).status_code == 200
    edited = {**original, 'revision': 1, 'title': 'Moved', 'start': '2026-10-30T09:00:00+01:00', 'end': '2026-10-30T10:00:00+01:00'}
    result = owner.put(path + '/' + original['id'], json=edited)
    assert result.status_code == 200, result.text
    retry = owner.put(path + '/' + original['id'], json=edited)
    assert retry.status_code == 200, retry.text
    assert retry.json()['revision'] == 2
    assert stranger.put(path + '/' + original['id'], json=edited).status_code == 404
    assert owner.put(path + '/' + original['id'], json={**edited, 'title': 'Stale overwrite'}).status_code == 409
    undo = {**original, 'revision': 2}
    restored = owner.put(path + '/' + original['id'], json=undo)
    assert restored.status_code == 200 and restored.json()['title'] == original['title']
    assert restored.json()['revision'] == 3
    assert owner.put(path + '/' + original['id'], json=edited).status_code == 409
