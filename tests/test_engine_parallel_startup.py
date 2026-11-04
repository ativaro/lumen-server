from concurrent.futures import ThreadPoolExecutor
import threading

import httpx
import pytest

from server import engine as e
from test_engine_lifecycle import engines as engines, Process


@pytest.fixture(autouse=True)
def transitions(monkeypatch):
    monkeypatch.setattr(e, '_pending', {}, raising=False)


def test_independent_cold_starts_reach_health_without_waiting_for_each_other(engines, monkeypatch):
    entered = threading.Barrier(3)
    release = threading.Event()

    def health(*args, **kwargs):
        entered.wait(timeout=3)
        assert release.wait(3)
        return httpx.Response(200)

    monkeypatch.setattr(e.httpx, 'get', health)
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(e.engine, user, candidate={}) for user in ('one', 'two')]
        try:
            entered.wait(timeout=3)
        finally:
            release.set()
        assert all(call.result(timeout=3)[0].startswith('http://127.0.0.1:') for call in calls)
    assert len(engines.children) == engines.maximum == 2


def test_same_key_waiters_share_one_starting_process(engines, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def health(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return httpx.Response(200)

    monkeypatch.setattr(e.httpx, 'get', health)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(e.engine, 'one', candidate={})
        try:
            assert entered.wait(3)
            second = pool.submit(e.engine, 'one', candidate={})
        finally:
            release.set()
        assert first.result(timeout=3) == second.result(timeout=3)
    assert len(engines.children) == 1


def test_capacity_is_reserved_before_process_creation(engines, monkeypatch):
    entered = threading.Barrier(5)
    release = threading.Event()
    spawn = e.subprocess.Popen

    def delayed_spawn(*args, **kwargs):
        entered.wait(timeout=3)
        assert release.wait(3)
        return spawn(*args, **kwargs)

    monkeypatch.setattr(e.subprocess, 'Popen', delayed_spawn)
    with ThreadPoolExecutor(max_workers=5) as pool:
        calls = [pool.submit(e.engine, str(index), candidate={}) for index in range(4)]
        try:
            entered.wait(timeout=3)
            rejected = pool.submit(e.engine, 'overflow', candidate={})
            with pytest.raises(RuntimeError, match='Engine-Plätze'):
                rejected.result(timeout=1)
        finally:
            release.set()
        assert all(call.result(timeout=3) for call in calls)
    assert engines.maximum == 4


def test_slow_reap_allows_other_start_but_keeps_its_capacity_slot(engines):
    for user in ('one', 'two', 'three'):
        e.engine(user, candidate={})
    entered, release = threading.Event(), threading.Event()

    def slow_wait():
        entered.set()
        assert release.wait(3)

    engines.children[0].before_wait = slow_wait
    with ThreadPoolExecutor(max_workers=2) as pool:
        stopping = pool.submit(e.finish_setup, 'one')
        try:
            assert entered.wait(3)
            assert pool.submit(e.engine, 'four', candidate={}).result(timeout=1)
            with pytest.raises(RuntimeError, match='Engine-Plätze'):
                pool.submit(e.engine, 'five', candidate={}).result(timeout=1)
        finally:
            release.set()
        stopping.result(timeout=3)
    assert engines.maximum == 4 and not engines.children[0].alive


@pytest.mark.parametrize('change', ['config', 'origin', 'native'])
def test_startup_never_publishes_a_revoked_configuration(engines, monkeypatch, change):
    entered, release = threading.Event(), threading.Event()
    revoked = False
    config = {'provider': 'fixture', 'model': 'fixture/model', 'base_url': 'https://fixture.example/v1'}
    monkeypatch.setattr(e, 'load_config', lambda _: dict(config))
    monkeypatch.setattr(e, 'provider_origin_allowed', lambda _: not revoked or change != 'origin')

    def check():
        if revoked and change == 'native':
            raise RuntimeError('Synthetic task revoked')

    native = dict(id='fixture', url='http://127.0.0.1:1/mcp', port=1, token='synthetic', check=check)

    def health(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return httpx.Response(200)

    monkeypatch.setattr(e.httpx, 'get', health)
    with ThreadPoolExecutor(max_workers=1) as pool:
        call = pool.submit(e.engine, 'one', **({'native': native} if change == 'native' else {}))
        try:
            assert entered.wait(3)
            revoked = True
            if change == 'config':
                config['model'] = 'fixture/changed'
        finally:
            release.set()
        with pytest.raises(RuntimeError):
            call.result(timeout=3)
    assert not e._processes and not e._pending and not engines.children[0].alive


def test_failed_cleanup_releases_all_transition_claims_but_keeps_unreaped_slots(engines):
    import time

    failed = [Process('first'), Process('second')]
    for index, proc in enumerate(failed):
        proc.error = True
        e._processes[('one', 'account', 'setup:' + str(index))] = (proc, '', '', time.monotonic())
    with pytest.raises(RuntimeError, match='reap failure'):
        e.finish_setup('one')
    assert len(e._processes) == 2 and not e._pending
    assert all(('wait', 5) in proc.calls and proc.alive for proc in failed)
    assert e.engine('other', candidate={})


def test_failed_startup_reap_never_becomes_a_reusable_cached_engine(engines, monkeypatch):
    engines.health = 503
    monkeypatch.setattr(e.time, 'sleep', lambda _: None)
    spawn = e.subprocess.Popen

    def child(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        proc.error = True
        return proc

    monkeypatch.setattr(e.subprocess, 'Popen', child)
    for _ in range(2):
        with pytest.raises(RuntimeError, match='reap failure'):
            e.engine('one', candidate={})
    assert len(engines.children) == 1 and len(e._processes) == 1 and not e._pending
