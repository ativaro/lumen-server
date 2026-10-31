"""Reused sockets never reuse another account's transaction or session state."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from server.db import close_pool, connection
from test_auth import account


@pytest.fixture(autouse=True)
def fresh_pool(isolated_database):
    close_pool()
    yield
    close_pool()


def test_reuse_rolls_back_errors_and_clears_session_state():
    _, user = account()
    with connection(user['id']) as db:
        first = db.execute('SELECT pg_backend_pid() AS pid').fetchone()['pid']
        db.execute("SET application_name='must-not-survive'")
    with pytest.raises(RuntimeError):
        with connection(user['id']) as db:
            db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,ROW(%s,NULL)::lumen_data_owner,%s,'note','rollback','test')",
                       (uuid4(), user['id'], user['id']))
            raise RuntimeError('rollback')
    with connection() as db:
        row = db.execute("SELECT pg_backend_pid() pid,current_user role,current_setting('lumen.user_id',true) actor,current_setting('application_name') app").fetchone()
        assert row['pid'] == first
        assert row['role'] != 'lumen_app' and not row['actor'] and row['app'] != 'must-not-survive'
        assert db.execute("SELECT count(*) n FROM documents WHERE title='rollback'").fetchone()['n'] == 0


def test_concurrent_accounts_and_nested_transactions_remain_independent():
    a, first = account()
    b, second = account()
    a.post('/api/documents', json={'title':'first only','body':'A'})
    b.post('/api/documents', json={'title':'second only','body':'B'})

    def read(user):
        with connection(user['id']) as outer:
            row = outer.execute("SELECT pg_backend_pid() pid,current_user role,lumen_uid() actor").fetchone()
            assert row['role'] == 'lumen_app' and row['actor'] == user['id']
            titles = {r['title'] for r in outer.execute('SELECT title FROM documents').fetchall()}
            assert titles == ({'first only'} if user['id'] == first['id'] else {'second only'})
            with connection() as inner:
                assert inner.execute('SELECT pg_backend_pid() pid').fetchone()['pid'] != row['pid']
            assert outer.execute('SELECT lumen_uid() actor').fetchone()['actor'] == user['id']

    with ThreadPoolExecutor(max_workers=12) as executor:
        list(executor.map(read, [first, second] * 12))


def test_streamed_authority_can_close_on_the_event_loop_thread():
    from server.db import _connections

    _, user = account()
    pool = _connections()
    requests = pool.get_stats().get('requests_num', 0)
    manager = connection(user['id'])
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(manager.__enter__).result()
        manager.__exit__(None, None, None)

        def read_again():
            with connection() as reused:
                row = reused.execute('SELECT pg_backend_pid() AS pid,current_user AS role,lumen_uid() AS actor').fetchone()
                assert row['role'] != 'lumen_app' and row['actor'] is None
                with connection() as nested:
                    assert nested.execute('SELECT pg_backend_pid() AS pid').fetchone()['pid'] != row['pid']

        executor.submit(read_again).result()
    assert pool.get_stats()['requests_num'] == requests + 2
