"""Storage regressions without services or personal configuration.

Run with python -B -m unittest discover -s tests -p test_storage_sync_regressions.py.
"""

import asyncio
from contextlib import contextmanager
import hashlib
import io
import os
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from psycopg.pq import TransactionStatus
from psycopg.sql import Composable
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile
from server import app, files, note_sync, storage
from server.data_ownership import DataOwner


class UploadBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_raw_uploads_use_slot_even_without_binary_content_type(self):
        routes = [
            ('POST', '/bridge/notes/assets/' + 'a' * 64),
            ('PUT', '/bridge/drive/uploads/' + str(uuid4())),
            ('PUT', '/api/drive/uploads/' + str(uuid4())),
            ('PUT', '/api/photos/locked/assets/' + str(uuid4())),
            ('POST', '/bridge/vault/' + str(uuid4())),
            ('POST', '/api/vault/personal/versions/' + str(uuid4())),
            ('POST', '/api/vault/shared/' + str(uuid4()) + '/versions/' + str(uuid4())),
        ]
        for method, path in routes:
            for media in ('text/plain', '', 'application/octet-stream'):
                with self.subTest(path=path, media=media):
                    acquired = []

                    @contextmanager
                    def slot(**kwargs):
                        acquired.append(kwargs)
                        yield

                    request = SimpleNamespace(method=method, url=SimpleNamespace(path=path),
                                              headers={'content-type': media, 'Origin': 'https://fixture'}, query_params={})

                    async def next_request(_):
                        return JSONResponse({})

                    with patch.dict(os.environ, {'LUMEN_ORIGIN': 'https://fixture'}), patch.object(storage, 'upload_slot', slot):
                        response = await app.boundaries(request, next_request)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(len(acquired), 1)

    async def test_note_storage_does_not_block_other_coroutines(self):
        released = threading.Event()
        entered = threading.Event()

        def save(*args, **kwargs):
            entered.set()
            self.assertTrue(released.wait(.5), 'storage blocked the event loop')
            return {'saved': True}

        class Request:
            async def stream(self):
                yield b'attachment'

        async def release():
            while not entered.is_set():
                await asyncio.sleep(.001)
            released.set()

        owner = DataOwner(uuid4())
        checksum = hashlib.sha256(b'attachment').hexdigest()
        @contextmanager
        def connection(actor):
            self.assertEqual(actor, owner.user_id)
            def execute(sql, args):
                self.assertEqual(args, (owner, checksum))
                self.assertIn("purpose='note_asset' AND data_owner=", sql)
                return SimpleNamespace(fetchone=lambda: None)
            yield SimpleNamespace(execute=execute)
        task = asyncio.create_task(release())
        try:
            with patch.object(files, 'immutable_file', save), patch.object(note_sync, 'authorized', return_value=owner), patch.object(note_sync, 'connection', connection), patch('server.sync_migration.legacy_query_scope', return_value=None):
                result = await note_sync.upload_asset(checksum, Request(), None, {'id': owner.user_id})
            self.assertTrue(result['saved'])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class UploadJournal(unittest.IsolatedAsyncioTestCase):
    async def upload(self, *, fail_write=False, fail_metadata=False, cancel_write=False):
        state = {'marker': False, 'file': None, 'reserved': False, 'journaled_at_put': False}
        owner = DataOwner(uuid4())
        entered, released, finished = threading.Event(), threading.Event(), threading.Event()

        class DB:
            def __init__(self, actor=None):
                self.changes = []
                self.locked = False
                self.owner_role = 'fixture_owner'
                self.role = 'lumen_app' if actor is not None else self.owner_role
                self.actor = str(actor) if actor is not None else None
                self.info = SimpleNamespace(transaction_status=TransactionStatus.INTRANS if actor is not None else TransactionStatus.IDLE)

            @contextmanager
            def transaction(self):
                changes, locked, role, actor = len(self.changes), self.locked, self.role, self.actor
                try:
                    yield self
                except BaseException:
                    del self.changes[changes:]
                    self.role, self.actor = role, actor
                    if not locked and self.locked:
                        self.locked = state['locked'] = False
                        finished.set()
                    raise

            def execute(self, sql, args=()):
                if isinstance(sql, Composable):
                    sql = sql.as_string()
                self.info.transaction_status = TransactionStatus.INTRANS
                value = None
                if sql.startswith('SELECT lumen_drive_folder_write('):
                    assert args == (owner, None) and self.actor == str(owner.user_id) and self.role == 'lumen_app'
                    value = {'yes': True}
                elif sql == 'SELECT current_role AS role':
                    value = {'role': self.role}
                elif sql == 'RESET ROLE':
                    self.role = self.owner_role
                elif sql.startswith('SET LOCAL ROLE '):
                    self.role = sql.removeprefix('SET LOCAL ROLE ').strip('"').replace('""', '"')
                elif sql.startswith('INSERT INTO storage_gc'):
                    self.changes.append(('marker', True))
                elif sql.startswith('DELETE FROM storage_gc'):
                    self.changes.append(('marker', False))
                elif 'SELECT 1 FROM storage_gc' in sql:
                    value = {'exists': True} if state['marker'] else None
                    self.locked = state['locked'] = bool(value)
                elif sql.startswith('INSERT INTO files'):
                    if fail_metadata:
                        raise HTTPException(409, 'synthetic metadata conflict')
                    value = {'id': args[0], 'family': args[7], 'storage_target': args[10], 'storage_key': None}
                    self.changes.append(('file', value))
                elif 'FROM files WHERE id=' in sql:
                    value = dict(self.changes).get('file', state['file'])
                    if value and 'AND storage_target=' in sql:
                        if value['storage_target'] != args[1] or (value['storage_key'] or str(value['id'])) != args[2]:
                            value = None
                return SimpleNamespace(fetchone=lambda: value)

        @contextmanager
        def connection(*args):
            db = DB(args[0] if args else None)
            principal = db.role, db.actor
            try:
                yield db
                self.assertEqual((db.role, db.actor), principal)
                state.update(db.changes)
            finally:
                self.assertEqual((db.role, db.actor), principal)
                db.info.transaction_status = TransactionStatus.IDLE
                if db.locked:
                    state['locked'] = False
                    finished.set()

        class Store:
            def put(self, key, stream):
                state['journaled_at_put'] = state['marker']
                state['reserved'] = True
                if cancel_write:
                    entered.set()
                    if not released.wait(.5):
                        raise AssertionError('test did not release worker')
                    stream.seek(0)
                    state['source_after_cancel'] = stream.read()
                if fail_write:
                    raise HTTPException(507, 'synthetic backend failure')

            def delete(self, key):
                state['reserved'] = False

        with tempfile.TemporaryDirectory(prefix='lumen-journal-regression-') as root, patch.dict(os.environ, {'HOME': root}), patch.object(files, 'connection', connection), patch.object(files, 'access'), patch.object(files, 'storage_target', return_value={'id': 'synthetic'}), patch.object(files, 'Objects', return_value=Store()), patch.object(files, 'check_quota'), patch.object(files, 'check_folder'), patch.object(files, 'event'), patch('server.mobile_devices.lock'), patch('server.drive_binding_migration.validate_upload'):
            upload = UploadFile(io.BytesIO(b'new content'), filename='new.txt')
            try:
                task = asyncio.create_task(files._accept_upload(upload, owner, None, {'id': owner.user_id}))
                if cancel_write:
                    self.assertTrue(await asyncio.to_thread(entered.wait, .5))
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    state['locked_after_cancel'] = state['locked']
                    released.set()
                    self.assertTrue(await asyncio.to_thread(finished.wait, .5))
                else:
                    await task
            except HTTPException:
                if not (fail_write or fail_metadata):
                    raise
        return state

    async def test_failed_new_write_retains_gc_owner_and_crypto_reservation(self):
        state = await self.upload(fail_write=True)
        self.assertTrue(state['journaled_at_put'])
        self.assertTrue(state['marker'])
        self.assertTrue(state['reserved'])
        self.assertIsNone(state['file'])

    async def test_metadata_failure_leaves_durable_cleanup_owner(self):
        state = await self.upload(fail_metadata=True)
        self.assertTrue(state['marker'])
        self.assertIsNone(state['file'])

    async def test_published_file_clears_marker_in_publication_transaction(self):
        state = await self.upload()
        self.assertTrue(state['journaled_at_put'])
        self.assertIsNotNone(state['file'])
        self.assertFalse(state['marker'])
        self.assertTrue(state['reserved'])

    async def test_cancelled_request_keeps_worker_source_and_gc_lock(self):
        state = await self.upload(cancel_write=True)
        self.assertTrue(state['locked_after_cancel'])
        self.assertEqual(state['source_after_cancel'], b'new content')
        self.assertIsNotNone(state['file'])
        self.assertFalse(state['marker'])

    async def test_collector_never_deletes_a_published_file(self):
        rows = [{'target_id': 'synthetic', 'key': 'published'}]

        class DB:
            def execute(self, sql, args=()):
                return SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: {'exists': True})

        @contextmanager
        def connection():
            yield DB()

        with patch.object(storage, 'connection', connection), patch.object(storage, 'target', return_value={}), patch.object(storage, 'Objects') as store:
            storage.collect_deleted()
        store.return_value.delete.assert_not_called()


if __name__ == '__main__':
    unittest.main()
