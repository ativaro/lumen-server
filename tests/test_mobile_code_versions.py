"""Saved Code versions remain private; restoring is an ordinary CAS edit."""
import pytest
from psycopg.errors import InsufficientPrivilege

from database import connection
from code_fixtures import case, grant_native
from code_fixtures import credential


def editable(value, **changes):
    return {**{key: value[key] for key in ('kind','title','description','definition','project_id','revision')}, **changes}


def test_mobile_versions_restore_as_new_revision_without_losing_later_content(case):
    client, _, _ = credential(case,'mobile',['code','tasks'])
    created = client.post('/api/code-library',json=dict(kind='tool',title='Erste Fassung',definition={'prompt':'Original'}))
    assert created.status_code == 200, created.text
    first = created.json(); path = '/api/code-library/'+first['id']
    changed = client.put(path,json=editable(first,title='Zweite Fassung',definition={'prompt':'Neu'}))
    assert changed.status_code == 200, changed.text
    second = changed.json()
    listing = client.get(path+'/versions')
    assert listing.status_code == 200, listing.text
    assert [item['revision'] for item in listing.json()['items']] == [2,1]
    historic = client.get(path+'/versions/1').json()
    assert historic['definition'] == {'prompt':'Original'}
    restored = client.put(path,json=editable(historic,revision=second['revision']))
    assert restored.status_code == 200, restored.text
    assert restored.json()['revision'] == 3
    assert restored.json()['definition'] == first['definition']
    assert client.get(path+'/versions/2').json()['definition'] == second['definition']
    assert [item['revision'] for item in client.get(path+'/versions').json()['items']] == [3,2,1]


def test_stale_restore_keeps_current_revision(case):
    client, _, _ = credential(case,'mobile',['code'])
    first = client.get('/api/code-library/'+case[4]['id']).json(); path = '/api/code-library/'+first['id']
    changed = client.put(path,json=editable(first,title='Neue Entscheidung'))
    assert changed.status_code == 200, changed.text
    assert client.put(path,json=editable(first)).status_code == 409
    assert client.get(path).json()['title'] == 'Neue Entscheidung'
    assert len(client.get(path+'/versions').json()['items']) == 2


def test_versions_require_current_capability_and_owner(case):
    client, user, _ = credential(case,'mobile',['code'])
    path = '/api/code-library/'+case[4]['id']
    assert case[2].get(path+'/versions').status_code == 404
    assert case[2].get(path+'/versions/1').status_code == 404
    assert client.get(path+'/versions').status_code == 200
    grant_native(case[0], user['device_id'], ['tasks'])
    assert client.get(path+'/versions').status_code == 403
    assert client.get(path+'/versions/1').status_code == 403


def test_version_snapshots_are_never_changed_and_go_only_with_their_active_owner(case):
    _, owner, _, foreign, entry, _ = case
    with connection(foreign['id']) as db:
        assert db.execute('SELECT * FROM code_library_versions WHERE entry_id=%s',(entry['id'],)).fetchall() == []
        assert db.execute('DELETE FROM code_library_versions WHERE entry_id=%s',(entry['id'],)).rowcount == 0
    with pytest.raises(InsufficientPrivilege), connection(owner['id']) as db:
        db.execute('UPDATE code_library_versions SET entry_id=entry_id WHERE entry_id=%s',(entry['id'],))
    with connection() as db:
        db.execute('UPDATE users SET active=false WHERE id=%s',(owner['id'],))
    with connection(owner['id']) as db:
        assert db.execute('DELETE FROM code_library_versions WHERE entry_id=%s',(entry['id'],)).rowcount == 0
        assert db.execute('SELECT * FROM code_library_versions WHERE entry_id=%s',(entry['id'],)).fetchall() == []
