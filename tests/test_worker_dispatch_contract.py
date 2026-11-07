"""Offline transaction-boundary regressions; runnable with unittest, no server/DB imports."""

import ast
import asyncio
import copy
import logging
from pathlib import Path
import sys
import types
import unittest


class AlreadyEnqueued(Exception):
    pass


class Stopped(Exception):
    pass


class Crash(Exception):
    pass


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class State:
    def __init__(self, generation=1):
        self.generation = generation
        self.jobs = []
        self.queued = False
        self.fail_ack = False
        self.race = None
        self.savepoint_rollbacks = 0


class DB:
    def __init__(self, state):
        self.state = state
        self.pending_jobs = []
        self.pending_ack = False

    def __enter__(self):
        return self

    def __exit__(self, kind, *args):
        if kind is None:
            self.state.jobs += self.pending_jobs
            self.state.queued |= self.pending_ack

    def execute(self, sql, args=()):
        if "FROM tasks WHERE id=" in sql:
            return Rows([{'found': 1}] if args[1] == self.state.generation else [])
        if "FROM outbox o" in sql:
            return Rows([] if self.state.queued else [{"task_id": "A", "generation": self.state.generation}])
        if "FROM procrastinate_jobs" in sql:
            locks = set(args)
            return Rows(
                [
                    r
                    for r in self.state.jobs + self.pending_jobs
                    if r["status"] == "todo" and r["queueing_lock"] in locks
                ]
            )
        if "UPDATE outbox SET queued=true" in sql:
            if self.state.fail_ack:
                raise Crash("after enqueue, before outbox commit")
            self.pending_ack = True
        return Rows([])

    def transaction(self):
        db = self

        class Savepoint:
            def __enter__(self):
                self.jobs = copy.deepcopy(db.pending_jobs)

            def __exit__(self, kind, *args):
                if kind:
                    db.pending_jobs = self.jobs
                    db.state.savepoint_rollbacks += 1

        return Savepoint()


class Task:
    def __init__(self, state):
        self.state = state

    def configure(self, **kwargs):
        self.options = kwargs
        return self

    def configure_task(self, name, **kwargs):
        assert name == "lumen.execute"
        return self.configure(**kwargs)

    def _defer(self, kwargs, external):
        row = dict(
            id=1,
            status="todo",
            task_name="lumen.execute",
            queueing_lock=self.options["queueing_lock"],
            args=kwargs,
        )
        if self.state.race:
            raced = copy.deepcopy(row)
            raced["args"] = self.state.race
            self.state.jobs.append(raced)
            self.state.race = None
            raise AlreadyEnqueued()
        if any(r["queueing_lock"] == row["queueing_lock"] and r["status"] == "todo" for r in self.state.jobs):
            raise AlreadyEnqueued()
        db = self.options.get("connection") if external else None
        (db.pending_jobs if db else self.state.jobs).append(row)
        return row["id"]

    def defer(self, **kwargs):
        return self._defer(kwargs, True)

    async def defer_async(self, **kwargs):
        return self._defer(kwargs, False)


def dispatch_once(state):
    root = Path(__file__).parents[1]
    nodes = [
        n
        for n in ast.parse((root / "server/worker.py").read_text()).body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.name in ("dispatch", "_dispatch_pending", "_dispatch_outbox", "_enqueue", "_queue_receipt")
        or isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id=="PENDING_TASKS" for t in n.targets)
    ]
    package = types.ModuleType("dispatch_audit")
    package.__path__ = []
    modules = {"dispatch_audit": package}
    for name in ("routines", "device_schedules", "document_index", "inbox_processing", "inbox_sync", "calendar_cache"):
        module = types.ModuleType("dispatch_audit." + name)
        module.tick = lambda: None
        module.enqueue = lambda *args: None
        modules[module.__name__] = module
    vault_cleanups = []
    unlocks = types.ModuleType("dispatch_audit.vault_remote_unlock")
    unlocks.cleanup = lambda db: vault_cleanups.append(db)
    modules[unlocks.__name__] = unlocks
    previous = {name: sys.modules.get(name) for name in modules}
    sys.modules.update(modules)

    async def stop(*args):
        raise Stopped()

    namespace = dict(
        __name__="dispatch_audit.worker",
        __package__="dispatch_audit",
        asyncio=types.SimpleNamespace(sleep=stop,to_thread=asyncio.to_thread),
        os=types.SimpleNamespace(getenv=lambda name, default=None: default),
        connection=lambda: DB(state),
        execute=Task(state),
        _dispatch_queue=Task(state),
        # This offline fixture covers legacy jobs; real app fences use the PG suite.
        desktop_app_tasks=types.SimpleNamespace(worker_lock=lambda db, identity: False, Denied=type('Denied', (Exception,), {})),
        recover_expired=lambda db: None,
        logging=logging,
        procrastinate=types.SimpleNamespace(
            exceptions=types.SimpleNamespace(AlreadyEnqueued=AlreadyEnqueued)
        ),
    )
    try:
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "server/worker.py", "exec"), namespace)
        try:
            asyncio.run(namespace["dispatch"]())
        except Stopped:
            assert len(vault_cleanups) == 1 and isinstance(vault_cleanups[0], DB)
    finally:
        for name, original in previous.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


def queued(lock, generation=1, **extra):
    return dict(
        id=1,
        status="todo",
        task_name="lumen.execute",
        queueing_lock=lock,
        args=dict(task_id="A", generation=generation, **extra),
    )


class DispatchContractTests(unittest.TestCase):
    def test_enqueue_and_ack_roll_back_together_then_retry_once(self):
        state = State()
        state.fail_ack = True
        with self.assertRaises(Crash):
            dispatch_once(state)
        self.assertEqual(state.jobs, [], "Queue INSERT escaped the outbox transaction")
        self.assertFalse(state.queued)
        state.fail_ack = False
        dispatch_once(state)
        self.assertEqual(len(state.jobs), 1)
        self.assertTrue(state.queued)
        self.assertEqual(state.jobs[0]["queueing_lock"], "A:1")
        dispatch_once(state)
        self.assertEqual(len(state.jobs), 1)

    def test_legacy_same_generation_receipt_is_adopted_without_replay(self):
        state = State()
        row = queued("A")
        row["args"].pop("generation")
        state.jobs = [row]
        dispatch_once(state)
        self.assertTrue(state.queued)
        self.assertEqual(state.jobs, [row])

    def test_old_generation_keeps_its_job_and_new_generation_has_own_key(self):
        state = State(2)
        old = queued("A")
        state.jobs = [old]
        dispatch_once(state)
        self.assertTrue(state.queued)
        self.assertEqual(state.jobs[0], old)
        self.assertEqual(state.jobs[1]["queueing_lock"], "A:2")
        self.assertEqual(state.jobs[1]["args"]["generation"], 2)

    def test_changed_current_lock_payload_is_not_acknowledged_or_overwritten(self):
        state = State(2)
        wrong = queued("A:2", 2, unknown="unsafe")
        state.jobs = [wrong]
        dispatch_once(state)
        self.assertFalse(state.queued)
        self.assertEqual(state.jobs, [wrong])

    def test_unknown_legacy_receipt_is_not_replayed_or_overwritten(self):
        state = State(2)
        wrong = queued("A", 1, unknown="unsafe")
        state.jobs = [wrong]
        dispatch_once(state)
        self.assertFalse(state.queued)
        self.assertEqual(state.jobs, [wrong])

    def test_receipts_with_ambiguous_generation_are_not_adopted(self):
        for lock, generation in (("A:1", None), ("A", True), ("A", 0)):
            with self.subTest(lock=lock, generation=generation):
                state = State()
                wrong = queued(lock, generation)
                if generation is None:
                    wrong["args"].pop("generation")
                state.jobs = [wrong]
                dispatch_once(state)
                self.assertFalse(state.queued)
                self.assertEqual(state.jobs, [wrong])

    def test_same_generation_race_reconciles_after_savepoint_rollback(self):
        state = State()
        state.race = {"task_id": "A", "generation": 1}
        dispatch_once(state)
        self.assertTrue(state.queued)
        self.assertEqual(len(state.jobs), 1)
        self.assertEqual(state.savepoint_rollbacks, 1)

    def test_changed_race_payload_stays_pending_without_service_failure(self):
        state = State()
        state.race = {"task_id": "OTHER", "generation": 1}
        dispatch_once(state)
        self.assertFalse(state.queued)
        self.assertEqual(len(state.jobs), 1)
        self.assertEqual(state.jobs[0]["args"]["task_id"], "OTHER")


if __name__ == "__main__":
    unittest.main()
