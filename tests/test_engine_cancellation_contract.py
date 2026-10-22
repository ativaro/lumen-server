"""Offline real-function regression: abort does not release the pending HTTP request."""

import ast
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import json
from pathlib import Path
import sys
import threading
import time
import types
import unittest


class Cancelled(Exception):
    pass


class TransportError(Exception):
    pass


class EngineCancellationTests(unittest.TestCase):
    def setUp(self):
        self.started = threading.Event()
        self.aborted = threading.Event()
        self.released = threading.Event()
        self.closed = threading.Event()
        self.request_cancelled = threading.Event()
        self.deleted = threading.Event()
        self.calls = []
        self.abort_failure = False
        self.abort_stalled = False
        self.delete_failure = False
        self.delete_stalled = False
        self.success = False
        case = self

        class Reply:
            def raise_for_status(self):
                pass

            def json(self):
                return {
                    "id": "session",
                    "info": {
                        "role": "assistant",
                        "time": {"completed": 1},
                        "structured": {"action": "answer", "text": "actual result"},
                    },
                    "parts": [],
                }

        class SyncClient:
            def __init__(self, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def post(self, path, **kw):
                case.calls.append(path)
                if path == "/session":
                    return Reply()
                if path.endswith("/abort"):
                    case.aborted.set()
                    if case.abort_failure:
                        raise TransportError()
                    return Reply()
                if path.endswith("/message"):
                    case.started.set()
                    if not case.success:
                        case.released.wait(3)
                    return Reply()
                raise AssertionError(path)

            def delete(self, path, **kw):
                case.deleted.set()
                if case.delete_failure:
                    raise TransportError()
                if case.delete_stalled:
                    case.released.wait(3)
                return Reply()

        class AsyncClient:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                case.closed.set()

            async def post(self, path, **kw):
                case.calls.append(path)
                if path.endswith("/abort"):
                    case.aborted.set()
                    if case.abort_stalled:
                        await asyncio.Future()
                    if case.abort_failure:
                        raise TransportError()
                    return Reply()
                if path.endswith("/message"):
                    case.started.set()
                    if case.success:
                        return Reply()
                    try:
                        await asyncio.Future()
                    finally:
                        case.request_cancelled.set()
                raise AssertionError(path)

            async def delete(self, path, **kw):
                case.deleted.set()
                if case.delete_failure:
                    raise TransportError()
                if case.delete_stalled:
                    await asyncio.Future()
                return Reply()

        @contextmanager
        def connection(*args):
            class DB:
                def execute(self, *args):
                    pass

            yield DB()

        package = types.ModuleType("engine_audit")
        package.__path__ = []
        persona = types.ModuleType("engine_audit.persona")
        persona.load = lambda *a: {}
        persona.instruction = lambda *a: ""
        service = types.ModuleType("engine_audit.service_tasks")

        class Decision:
            @staticmethod
            def model_json_schema():
                return {}

        service.Decision = Decision
        self.modules = {m.__name__: m for m in (package, persona, service)}
        self.previous = {name: sys.modules.get(name) for name in self.modules}
        sys.modules.update(self.modules)
        self.namespace = dict(
            __name__="engine_audit.engine",
            __package__="engine_audit",
            __file__=str(Path(__file__).parents[1] / "server/engine.py"),
            Path=Path,
            asyncio=asyncio,
            ThreadPoolExecutor=ThreadPoolExecutor,
            nullcontext=nullcontext,
            time=time,
            json=json,
            connection=connection,
            httpx=types.SimpleNamespace(Client=SyncClient, AsyncClient=AsyncClient, HTTPError=TransportError),
            engine=lambda *a, **k: ("synthetic", "synthetic"),
            load_config=lambda *a: {"model": "test/model"},
        )
        path = Path(__file__).parents[1] / "server/engine.py"
        nodes = [
            n
            for n in ast.parse(path.read_text()).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name in ("respond", "assistant_messages", "_structured_response", "service_strategy")
        ]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "server/engine.py", "exec"), self.namespace)

    def tearDown(self):
        self.released.set()
        for name, original in self.previous.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    def run_cancelled(self, **extra):
        errors = []
        finished = threading.Event()

        def check():
            if self.started.is_set():
                raise Cancelled("User cancelled")

        def run():
            try:
                self.namespace["respond"](
                    dict(
                        id="task",
                        actor_id="user",
                        title="Synthetic",
                        prompt="Synthetic",
                        _service_protocol="Only a decision",
                        **extra,
                    ),
                    "",
                    check,
                )
            except BaseException as error:
                errors.append(error)
            finally:
                finished.set()

        runner = threading.Thread(target=run, name="audit-engine-cancellation")
        runner.start()
        try:
            self.assertTrue(self.aborted.wait(2), "Abort must be sent while the request is still pending")
            self.assertTrue(
                finished.wait(0.35), "Worker is waiting for the independently blocked HTTP request"
            )
            self.assertTrue(self.request_cancelled.is_set())
            self.assertTrue(self.closed.is_set())
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], Cancelled)
        finally:
            self.released.set()
            runner.join(4)
        self.assertFalse(runner.is_alive())
        self.assertFalse(any(t.name.startswith("ThreadPoolExecutor") for t in threading.enumerate()))

    def test_abort_without_response_completion_cancels_request_and_frees_worker(self):
        self.run_cancelled()

    def test_abort_transport_failure_preserves_cancel_and_still_joins_request(self):
        self.abort_failure = True
        self.run_cancelled()

    def test_ephemeral_delete_failure_cannot_replace_original_cancellation(self):
        self.delete_failure = True
        self.run_cancelled(_ephemeral=True)
        self.assertTrue(self.deleted.is_set())

    def test_ephemeral_delete_stall_is_bounded_and_cannot_hold_worker(self):
        self.delete_stalled = True
        original_timeout = asyncio.timeout
        self.namespace["asyncio"] = types.SimpleNamespace(
            run=asyncio.run,
            create_task=asyncio.create_task,
            wait=asyncio.wait,
            gather=asyncio.gather,
            timeout=lambda seconds: original_timeout(0.02),
        )
        self.run_cancelled(_ephemeral=True)
        self.assertTrue(self.deleted.is_set())

    def test_success_keeps_structured_result_and_aborts_session(self):
        self.success = True
        result = self.namespace["respond"](
            dict(
                id="task",
                actor_id="user",
                title="Synthetic",
                prompt="Synthetic",
                _service_protocol="Only a decision",
            ),
            "",
            lambda: None,
        )
        self.assertEqual(json.loads(result), {"action": "answer", "text": "actual result"})
        self.assertTrue(self.aborted.is_set())
        self.assertFalse(any("/message" in call and call.startswith("GET ") for call in self.calls))

    def test_revocation_before_scheduled_request_never_submits_source_text(self):
        checks = 0

        def check():
            nonlocal checks
            checks += 1
            if checks == 2:
                raise Cancelled("Source revoked")

        with self.assertRaises(Cancelled):
            asyncio.run(
                self.namespace["_structured_response"]("synthetic", "synthetic", "session", {}, check, {})
            )
        self.assertFalse(self.started.is_set())
        self.assertTrue(self.aborted.is_set())
        self.assertTrue(self.closed.is_set())

    def test_stalled_abort_is_bounded_and_cannot_leave_request_running(self):
        self.abort_stalled = True
        original_timeout = asyncio.timeout
        self.namespace["asyncio"] = types.SimpleNamespace(
            run=asyncio.run,
            create_task=asyncio.create_task,
            wait=asyncio.wait,
            gather=asyncio.gather,
            timeout=lambda seconds: original_timeout(0.02),
        )
        self.run_cancelled()

    def test_revoked_provider_origin_never_submits_source_text(self):
        self.namespace["provider_origin_allowed"] = lambda origin: False
        with self.assertRaisesRegex(RuntimeError, "nicht mehr"):
            asyncio.run(
                self.namespace["_structured_response"](
                    "synthetic", "synthetic", "session", {}, lambda: None, {"base_url": "synthetic"}
                )
            )
        self.assertFalse(self.started.is_set())
        self.assertTrue(self.aborted.is_set())
        self.assertTrue(self.closed.is_set())


if __name__ == "__main__":
    unittest.main()
