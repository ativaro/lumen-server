"""Validation-only fixed CONNECT gate. No URL routing or TLS termination."""
import asyncio
import os
from pathlib import Path
import threading
import time


class FixedConnect:
    def __init__(self, path, hostname, upstream, deadline):
        self.path, self.authority = Path(path), hostname + ':443'
        self.upstream, self.deadline = upstream, deadline
        self.ready = threading.Event()
        self.accepted = 0
        self.records, self.errors = [], []
        self.loop, self.server, self.tasks = None, None, set()

    def admit(self, reader, writer):
        # Regular callback: reject before allocating our per-connection record or Task.
        if self.accepted >= 4:
            writer.close()
            self.server.close()
            self.fail('connection_budget_exhausted')
            return
        self.accepted += 1
        task = self.loop.create_task(self.client(reader, writer))
        self.tasks.add(task)
        if self.accepted == 4:
            self.server.close()  # Existing four streams can finish; no further accepts.

    def fail(self, reason):
        if not self.errors:
            self.errors.append(reason)

    async def client(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        upstream = None
        record = {'bytes': 0, 'authority_matched': False}
        self.records.append(record)
        try:
            raw = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), timeout=5)
            assert len(raw) <= 16 * 1024
            lines = raw.decode('ascii').split('\r\n')
            assert lines[0] == 'CONNECT ' + self.authority + ' HTTP/1.1'
            assert not any(line.lower().startswith('proxy-authorization:') for line in lines[1:])
            record['authority_matched'] = True
            remote, upstream = await asyncio.wait_for(asyncio.open_connection(*self.upstream), timeout=5)
            writer.write(b'HTTP/1.1 200 Connection Established\r\n\r\n')
            await writer.drain()

            async def copy(source, target):
                while True:
                    left = self.deadline - time.monotonic()
                    assert left > 0
                    data = await asyncio.wait_for(source.read(32 * 1024), timeout=left)
                    if not data:
                        if target.can_write_eof():
                            target.write_eof()
                        return
                    record['bytes'] += len(data)
                    assert record['bytes'] <= 8 * 1024**2
                    target.write(data)
                    await target.drain()
            await asyncio.gather(copy(reader, upstream), copy(remote, writer))
        except asyncio.CancelledError:
            raise
        except Exception:
            self.fail('fixed_connect_failed')  # Never headers, data or error text.
        finally:
            for stream in (upstream, writer):
                if stream is not None:
                    stream.close()
            self.tasks.discard(task)

    async def serve(self):
        assert not self.path.exists()
        self.server = await asyncio.start_unix_server(self.admit, str(self.path), limit=16 * 1024, backlog=4)
        os.chmod(self.path, 0o600)
        self.ready.set()
        await asyncio.Event().wait()

    def start(self):
        self.loop = asyncio.new_event_loop()
        def run():
            asyncio.set_event_loop(self.loop)
            main = self.loop.create_task(self.serve())
            try:
                self.loop.run_until_complete(main)
            except asyncio.CancelledError:
                pass
            finally:
                if self.server is not None: self.server.close()
                for task in asyncio.all_tasks(self.loop):
                    task.cancel()
                self.loop.run_until_complete(asyncio.gather(*asyncio.all_tasks(self.loop), return_exceptions=True))
                self.loop.close()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert self.ready.wait(5) and self.thread.is_alive()
        return self

    def close(self):
        self.loop.call_soon_threadsafe(lambda: [task.cancel() for task in asyncio.all_tasks(self.loop)])
        self.thread.join(3)
        assert not self.thread.is_alive()
        self.path.unlink(missing_ok=True)
