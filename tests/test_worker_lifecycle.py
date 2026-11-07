import asyncio
from contextlib import asynccontextmanager, contextmanager

import pytest

from server import memory_retrieval, memory_service, worker


@pytest.mark.parametrize("failure", [False, True])
def test_worker_owns_model_until_all_jobs_and_pool_stop(monkeypatch, tmp_path, failure):
    events = []
    active = set()

    @contextmanager
    def resident(home):
        assert home == tmp_path
        events.append("model started")
        try:
            yield
        finally:
            assert not active
            assert events[-1] == "pool stopped"
            events.append("model stopped")

    @asynccontextmanager
    async def pool():
        try:
            yield
        finally:
            assert not active
            events.append("pool stopped")

    @contextmanager
    def connection():
        class Database:
            def execute(self, *args):
                return self

            def fetchone(self):
                return {"found": True}

        yield Database()

    async def job(name):
        assert events == ["model started"]
        active.add(name)
        try:
            await asyncio.sleep(0)
            if name == "default":
                if failure:
                    raise RuntimeError("worker failed")
                return
            await asyncio.Event().wait()
        finally:
            active.remove(name)

    monkeypatch.setattr(memory_retrieval, "home", lambda: tmp_path)
    monkeypatch.setattr(memory_service, "resident", resident)
    monkeypatch.setattr(worker, "migrate", lambda: None)
    monkeypatch.setattr(worker, "connection", connection)
    monkeypatch.setattr(worker.queue, "open_async", pool)
    monkeypatch.setattr(worker, "dispatch", lambda: job("dispatch"))
    monkeypatch.setattr(worker, "dispatch_photos", lambda: job("photos-scheduler"))
    monkeypatch.setattr(worker.queue, "run_worker_async", lambda *, queues, **kw: job(queues[0]))
    if failure:
        with pytest.raises(RuntimeError, match="worker failed"):
            asyncio.run(worker.main())
    else:
        asyncio.run(worker.main())
    assert events == ["model started", "pool stopped", "model stopped"]
