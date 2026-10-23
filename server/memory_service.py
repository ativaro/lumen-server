"""Server-only resident encoder; private Unix IPC without database credentials."""

from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from uuid import UUID

if __package__:
    from .memory_core import Entry, eligible
    from .memory_embedding import Encoder
    from .memory_index import Index
    from .memory_local import availability, MAX_INPUT
else:
    from memory_core import Entry, eligible
    from memory_embedding import Encoder
    from memory_index import Index
    from memory_local import availability, MAX_INPUT

BUNDLED_HOME = Path("/opt/lumen-memory")


def directory(data, create=False):
    path = Path(data).resolve() / "memory-search"
    if create:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.lstat()
    # Setgid inherited from a data volume grants no additional access.
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & ~stat.S_ISGID != 0o700
    ):
        raise ValueError("Search IPC directory must be private and owned")
    return path


def cache_path(data, boundary, project):
    if str(UUID(boundary)) != boundary or project not in ("memory", "note"):
        raise ValueError("Invalid search boundary")
    key = hashlib.sha256((boundary + "\0" + project).encode()).hexdigest()
    path = Path(data).resolve() / "memory-index/accounts" / boundary / (key + ".sqlite3")
    if path.resolve() != path:
        raise ValueError("Search cache must not follow links")
    return path


def connect(data, timeout=3):
    descriptor = os.open(directory(data), os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    client = socket.socket(socket.AF_UNIX)
    try:
        client.settimeout(timeout)
        # Resolve the private directory by fd, including long configured data paths.
        client.connect(f"/proc/self/fd/{descriptor}/model.sock")
        return client
    except BaseException:
        client.close()
        raise
    finally:
        os.close(descriptor)


def receive(client, deadline):
    def exact(size):
        blocks = []
        while size:
            client.settimeout(max(0.001, deadline - time.monotonic()))
            if time.monotonic() >= deadline:
                raise TimeoutError("Search IPC deadline")
            block = client.recv(min(size, 65536))
            if not block:
                raise OSError("Closed search IPC")
            blocks.append(block)
            size -= len(block)
        return b"".join(blocks)

    size = struct.unpack("!I", exact(4))[0]
    if not 0 < size <= MAX_INPUT:
        raise ValueError("Search frame exceeds budget")
    return exact(size)


def send(client, value, deadline):
    payload = json.dumps(value, ensure_ascii=False).encode()
    if len(payload) > MAX_INPUT:
        raise ValueError("Search frame exceeds budget")
    if time.monotonic() >= deadline:
        raise TimeoutError("Search IPC deadline")
    client.settimeout(deadline - time.monotonic())
    client.sendall(struct.pack("!I", len(payload)) + payload)


def exchange(data, request, timeout=3):
    deadline = time.monotonic() + timeout
    with connect(data, timeout) as client:
        send(client, dict(request, expires=deadline), deadline)
        return json.loads(receive(client, deadline))


def status(data=None):
    try:
        return exchange(data or os.getenv("LUMEN_DATA", ".runtime/data"), dict(op="status"), timeout=0.25)
    except (OSError, ValueError):
        return dict(loaded=False)


def retrieve(entries, query, *, boundary, home, cache, project=""):
    empty = dict(mode="text", reason="unavailable", scores={})
    try:
        if not availability(home):
            return dict(empty, reason="not_installed")
        entries = eligible(entries, boundary, project)
        if not query.strip() or not entries:
            return dict(empty, reason="no_sources")
        budget = 64000
        for entry in entries:
            budget += len(entry.title.encode()) + len(entry.text.encode()) + 1000
            if budget > MAX_INPUT:
                return dict(empty, reason="capacity")
        data = os.getenv("LUMEN_DATA", ".runtime/data")
        path = cache_path(data, boundary, project)
        if path.parent != Path(cache).resolve():
            raise ValueError("Unexpected search cache")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        index = Index(path)
        try:
            # The caller still holds the database ACL lock; the daemon never prepares snapshots.
            index.prepare(entries, boundary, project)
        finally:
            index.close()
        result = exchange(
            data,
            dict(
                op="search",
                home=str(Path(home).resolve()),
                boundary=boundary,
                project=project,
                query=query[:6000],
                entries=[asdict(e) for e in entries],
            ),
        )
        result["scores"] = {(identity, revision): score for identity, revision, score in result["scores"]}
        result["excerpts"] = {
            (identity, revision): text for identity, revision, text in result.get("excerpts", [])
        }
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        result = empty
    if Path(cache).is_dir():
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=cache, delete=False) as stream:
                json.dump({k: v for k, v in result.items() if k not in ("scores", "excerpts")}, stream)
            os.replace(stream.name, Path(cache) / "status.json")
        except OSError:
            pass
    return result


def search(request, home, data, encoder):
    if (
        request["home"] != str(home.resolve())
        or not isinstance(request["query"], str)
        or len(request["query"]) > 6000
    ):
        raise ValueError("Invalid model or query")
    rows = request["entries"]
    if not isinstance(rows, list) or len(rows) > 5000:
        raise ValueError("Search entry budget")
    path = cache_path(data, request["boundary"], request["project"])
    if not path.is_file():
        raise ValueError("Search snapshot must be prepared by caller")
    entries = eligible([Entry(**row) for row in rows], request["boundary"], request["project"])
    index = Index(path)
    try:
        index.advance(entries, encoder, chunks=32)
        state = index.status()
        scores, positions = index.scores(entries, request["query"], encoder)
    finally:
        index.close()
    by_id = {(e.id, e.revision): e for e in entries}
    excerpts = []
    for key in sorted(scores, key=lambda k: (-scores[k], k))[:12]:
        if scores[key] >= 0.35:
            entry = by_id[key]
            excerpts.append([*key, encoder.excerpt(entry.title + "\n" + entry.text, positions[key])])
    result = dict(
        state, reason="", scores=[[*key, score] for key, score in scores.items()], excerpts=excerpts
    )
    pending = (path, entries, time.monotonic() + 20) if state["mode"] == "indexing" else None
    return result, pending


def run(home, data):
    root = directory(data, create=True)
    descriptor = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock = os.open("model.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=descriptor)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock)
        os.close(descriptor)
        return
    path = root / "model.sock"
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Unexpected search socket")
        path.unlink()
    encoder = Encoder(home / "model")
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(f"/proc/self/fd/{descriptor}/model.sock")
    path.chmod(0o600)
    inode = path.stat().st_ino
    listener.listen(16)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    started = time.monotonic()
    requests = 0
    pending = None
    try:
        while True:
            if pending and time.monotonic() >= pending[2]:
                pending = None
            listener.settimeout(0 if pending else 1)
            try:
                client, _ = listener.accept()
            except (BlockingIOError, socket.timeout):
                if pending:
                    cache, entries, expires = pending
                    index = Index(cache)
                    try:
                        index.advance(entries, encoder, chunks=32)
                        if index.status()["mode"] == "hybrid" or time.monotonic() >= expires:
                            pending = None
                    finally:
                        index.close()
                        cache = entries = None
                continue
            with client:
                deadline = time.monotonic() + 3
                try:
                    if (
                        struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
                        != os.getuid()
                    ):
                        continue
                    request = json.loads(receive(client, deadline))
                    if request["expires"] < time.monotonic():
                        raise ValueError("Expired search request")
                    if request.get("op") == "status":
                        import resource

                        result = dict(
                            loaded=True,
                            background_indexing=bool(pending),
                            pid=os.getpid(),
                            model_loads=1,
                            requests=requests,
                            uptime_seconds=round(time.monotonic() - started, 3),
                            peak_rss_mib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
                        )
                    elif request.get("op") == "search":
                        result, work = search(request, home, data, encoder)
                        requests += 1
                        if work:
                            # shortcut: retain only one background snapshot; later searches resume replaced work.
                            pending = work
                    else:
                        raise ValueError("Unknown search request")
                    send(client, result, deadline)
                except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
                    try:
                        send(client, dict(mode="text", reason="unavailable", scores=[]), deadline)
                    except (OSError, ValueError):
                        pass
                finally:
                    request = result = work = None
    finally:
        listener.close()
        if path.exists() and path.stat().st_ino == inode:
            path.unlink()
        os.close(descriptor)
        # Keep the lifetime lock open until native model teardown and process exit.


@contextmanager
def resident(home):
    stop = threading.Event()
    data = Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve()

    def supervise():
        process = None
        try:
            while not stop.is_set():
                if (
                    (process is None or process.poll() is not None)
                    and availability(home)
                    and not status(data).get("loaded")
                ):
                    env = {
                        name: os.environ[name] for name in ("PATH", "LANG", "TMPDIR") if name in os.environ
                    }
                    env.update(
                        PYTHONDONTWRITEBYTECODE="1", TOKENIZERS_PARALLELISM="false", OPENBLAS_NUM_THREADS="1"
                    )
                    try:
                        process = subprocess.Popen(
                            [
                                str(home / "env/bin/python"),
                                str(Path(__file__).resolve()),
                                str(home),
                                str(data),
                            ],
                            env=env,
                            start_new_session=True,
                        )
                    except OSError:
                        process = None
                stop.wait(1)
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)

    thread = threading.Thread(target=supervise, name="lumen-memory-model", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=12)


if __name__ == "__main__":
    try:
        run(Path(sys.argv[1]), Path(sys.argv[2]))
    except Exception as error:
        print("Lumen search service unavailable: " + type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
