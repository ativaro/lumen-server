"""Native metadata needed by the project picker, without fetching mail or credentials."""
from database import connection
import native_worker
from test_auth import account
from test_inbox import setup, SECRET
from test_rust_api import rust_server as rust_server, auth
from test_inbox_tasks import inbox_target as inbox_target, create, draft as default_draft


def draft(**changes):
    return {**default_draft(), **changes}


def test_account_list_matches_public_contract_and_hides_foreign_accounts(rust_server, monkeypatch, tmp_path):
    owner, user, selected = setup(monkeypatch, tmp_path)
    native_worker.first_reads(selected['id'])  # its end changes `read_check` between the two answers below
    with connection(user['id']) as db:
        db.execute("UPDATE mail_accounts SET checked_at='2026-10-24 10:11:12.120+00' WHERE id=%s", (selected['id'],))
    expected = owner.get('/api/inbox/accounts')
    actual = rust_server.get('/api/inbox/accounts', headers=auth(owner))
    assert actual.status_code == expected.status_code == 200, actual.text
    assert actual.json() == expected.json()
    assert SECRET not in actual.text
    assert 'config_cipher' not in actual.text and 'synthetic-user' not in actual.text
    foreign, admin = account()
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (admin['id'],))
    assert rust_server.get('/api/inbox/accounts', headers=auth(foreign)).json() == []
    owner.delete('/api/inbox/accounts/' + selected['id']).raise_for_status()
    assert rust_server.get('/api/inbox/accounts', headers=auth(owner)).json() == []


def test_account_list_requires_the_current_mobile_inbox_grant(rust_server):
    from test_mobile_scopes import paired_mobile
    owner, _, mobile, device = paired_mobile()
    path = '/api/inbox/accounts'
    assert rust_server.get(path, headers=auth(mobile)).json() == []
    access = '/api/devices/' + device + '/data-access'
    owner.put(access, json={'areas': ['projects', 'tasks'], 'revision': owner.get(access).json()['revision']}).raise_for_status()
    assert rust_server.get(path, headers=auth(mobile)).status_code == 403


def same(native, owner, query):
    expected = owner.get('/api/inbox/tasks', params=query)
    actual = native.get('/api/inbox/tasks', params=query, headers=auth(owner))
    assert actual.status_code == expected.status_code == 200, actual.text
    assert actual.json() == expected.json()
    return actual.json()


def test_task_metadata_search_filters_and_current_date(inbox_target, rust_server):
    from datetime import date
    owner, _ = account()
    for title, due in [('Nothing due', None), ('Due today', date.today().isoformat()), ('Literal_%', '2026-11-01'), ('Later', '2026-11-05')]:
        create(owner, draft(title=title, due=due))
    done = create(owner, draft(title='Completed'))
    trash = create(owner, draft(title='Removed'))
    owner.patch('/api/inbox/tasks/' + done['id'], json={'revision': 1, 'done': True, 'trashed': False}).raise_for_status()
    owner.patch('/api/inbox/tasks/' + trash['id'], json={'revision': 1, 'done': False, 'trashed': True}).raise_for_status()
    for status in ('all', 'open', 'done', 'due', 'upcoming'):
        same(rust_server, owner, {'status': status, 'on': '2026-11-01'})
    assert same(rust_server, owner, {'search': '_%'})['items'][0]['title'] == 'Literal_%'
    same(rust_server, owner, {'trash': '1'})
    assert any(row['title'] == 'Due today' for row in same(rust_server, owner, {'status': 'due'})['items'])
    for query in ({'offset': 501}, {'offset': -1}, {'status': 'unknown'}, {'search': 'x' * 201}, {'on': 'not-a-date'}):
        assert rust_server.get('/api/inbox/tasks', params=query, headers=auth(owner)).status_code == 422


def test_task_metadata_pages_have_no_duplicates_or_foreign_rows(inbox_target, rust_server):
    owner, _ = account()
    other, _ = account()
    for index in range(101):
        create(owner, draft(title=f'Item {index:03d}', body='Saved task'))
    create(other, draft(title='Foreign task'))
    first = same(rust_server, owner, {})
    assert len(first['items']) == first['next'] == 100
    second = same(rust_server, owner, {'offset': first['next']})
    assert len(second['items']) == 1 and second['next'] is None
    assert len({row['id'] for row in first['items'] + second['items']}) == 101
    assert all(row['title'] != 'Foreign task' for row in first['items'] + second['items'])
