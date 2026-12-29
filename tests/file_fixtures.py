"""Test fixtures that publish immutable files the way the native writer stores them.

Rows go in under the caller's RLS role; objects are written with the test-side object store
(tests/object_store.py). Moved from the retired server/files.py writer; no route serves them.
"""
from contextlib import contextmanager, nullcontext
import hashlib
import io
import os
from pathlib import Path

from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from database import connection
from object_store import Objects, target as storage_target, _register_publication, _publication_lock


def storage():
    root = Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "files"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def access(user, owner, write=False, *, transaction=None):
    with nullcontext(transaction) if transaction is not None else connection(user["id"]) as db:
        role = db.execute("SELECT lumen_data_role(%s) AS role", (owner,)).fetchone()["role"]
    if not role or (write and role == "reader"):
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    return role


def event(db, owner, kind, payload):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
    db.execute("INSERT INTO events(data_owner,kind,payload) VALUES (%s,%s,%s)", (owner, kind, Jsonb(payload)))


@contextmanager
def _publication(db, destination, identity):
    """The caller owns metadata/commit; a separate committed marker survives rollback."""
    if db.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("Eine aktive Veröffentlichungstransaktion ist erforderlich.")
    key = str(identity)
    with connection() as marker:
        if marker.execute('SELECT 1 FROM files WHERE id=%s', (identity,)).fetchone():
            raise HTTPException(409, "Diese Dateikennung ist bereits belegt.")
        _register_publication(marker, destination['id'], key)
    with _publication_lock(db, destination['id'], key):
        yield
        db.execute('RESET ROLE')
        if not db.execute('SELECT 1 FROM files WHERE id=%s AND storage_target=%s AND coalesce(storage_key,id::text)=%s',
                          (identity, destination['id'], key)).fetchone():
            raise RuntimeError("Die Ergebnisdatei wurde nicht veröffentlicht.")
        db.execute('DELETE FROM storage_gc WHERE target_id=%s AND key=%s', (destination['id'], key))


def check_quota(db, owner, size):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
    with db.transaction(force_rollback=True):
        db.execute("RESET ROLE")
        stored = db.execute("SELECT COALESCE(sum(size),0) AS n FROM files WHERE data_owner=%s",(owner,)).fetchone()["n"]
    limit = os.getenv("LUMEN_USER_QUOTA_BYTES")
    if limit is not None and stored + size > int(limit):
        raise HTTPException(413, "Speicherlimit erreicht.")


def result_artifact(db, task, result, audio=None):
    """Deterministic task-owned ID: redelivery cannot create a second result file."""
    from uuid import uuid5, NAMESPACE_URL

    generation = task.get("generation", 1)
    suffix = ":" + str(generation) if generation > 1 else ""
    identity = uuid5(NAMESPACE_URL, "lumen-result:" + str(task["id"]) + suffix)
    content = result.encode() if audio is None else audio
    if len(content) > (2 if audio is None else 64) * 1024**2:
        raise RuntimeError("Ergebnis ist zu groß.")
    provenance = dict(purpose="task_result", data_owner=task["data_owner"], author_id=task["actor_id"], family=identity)
    def matches(row):
        return row is not None and all(str(row[key]) == str(value) for key, value in provenance.items())
    previous = db.execute(
        "SELECT purpose,data_owner,author_id,family,sha256,storage_target,coalesce(storage_key,id::text) storage_key FROM files WHERE id=%s",
        (identity,),
    ).fetchone()
    if previous:
        if not matches(previous):
            raise RuntimeError("Die Ergebnisdatei gehört nicht zu diesem Auftrag.")
        if previous["sha256"] != hashlib.sha256(content).hexdigest():
            raise RuntimeError("Die Ergebnisdatei wurde verändert.")
        with Objects(storage_target(previous["storage_target"])).open(previous["storage_key"]) as existing:
            if existing.read(len(content) + 1) != content:
                raise RuntimeError("Die Ergebnisdatei wurde verändert.")
        return identity
    check_quota(db, task["data_owner"], len(content))
    destination = storage_target(category="app_data")
    with _publication(db, destination, identity):
        Objects(destination).put(str(identity), io.BytesIO(content))
        published = db.execute(
            """INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'task_result') ON CONFLICT(id) DO NOTHING RETURNING *""",
            (
                identity,
                task["data_owner"],
                task["actor_id"],
                ("Lumen-Bericht-" if audio is None else "Lumen-Audio-")
                + str(task["id"])
                + ("-g" + str(generation) if generation > 1 else "")
                + (".md" if audio is None else ".wav"),
                "text/markdown" if audio is None else "audio/wav",
                len(content),
                hashlib.sha256(content).hexdigest(),
                identity,
                destination["id"],
            ),
        ).fetchone()
        if not matches(published):
            raise RuntimeError("Die Dateikennung wurde inzwischen anders belegt.")
    return identity


def immutable_file(
    identity,
    owner,
    user,
    name,
    content,
    mime="application/octet-stream",
    *,
    purpose="user",
    saved_from=None,
    transaction=None,
    encrypt=False,
    require_dedicated=False,
):
    """Verified immutable receipt; a borrowed active actor transaction remains caller-owned."""
    from object_store import dedicated, storage_errors

    if purpose not in ("user", "context", "note_asset", "task_result"):
        raise ValueError("Invalid file purpose")
    access(user, owner, True)
    source = io.BytesIO(content) if isinstance(content, bytes) else content
    source.seek(0, 2)
    size = source.tell()
    source.seek(0)
    digest = hashlib.file_digest(source, "sha256").hexdigest()
    source.seek(0)
    expected = dict(id=identity, data_owner=owner, author_id=user["id"], name=name, mime=mime,
                    size=size, sha256=digest, family=identity, purpose=purpose, saved_from=saved_from)

    def verified(row):
        if row is None or any(str(row[key]) != str(value) for key, value in expected.items()):
            raise HTTPException(409, "Diese Dateikennung wurde bereits anders verwendet.")
        key = row["storage_key"] or str(row["id"])
        with connection() as catalogue:
            item = catalogue.execute("SELECT size,sha256,header FROM storage_objects WHERE target_id=%s AND key=%s",
                                     (row["storage_target"], key)).fetchone()
        if (not item or item["size"] != size or item["sha256"] != digest
                or (encrypt and item["header"] is None)):
            raise HTTPException(409, "Die gespeicherte Dateireservierung stimmt nicht überein.")
        destination = storage_target(row["storage_target"])
        if purpose == "task_result" or require_dedicated:
            with storage_errors():
                dedicated(destination)
        with Objects(destination).open(key) as current:
            current.seek(0, 2)
            actual_size = current.tell()
            current.seek(0)
            if actual_size != size or hashlib.file_digest(current, "sha256").hexdigest() != digest:
                raise HTTPException(409, "Die gespeicherte Datei wurde verändert.")
        return row

    with (nullcontext(transaction) if transaction is not None else connection(user["id"])) as db:
        if db.info.transaction_status != TransactionStatus.INTRANS:
            raise RuntimeError("Eine aktive Veröffentlichungstransaktion ist erforderlich.")
        with db.transaction():
            caller = db.execute("SELECT current_role role,lumen_uid()::text actor").fetchone()
            if caller["role"] != "lumen_app" or caller["actor"] != str(user["id"]):
                raise HTTPException(403, "Die Dateitransaktion gehört nicht zu diesem Benutzer.")
            try:
                db.execute("SELECT lumen_lock_data_owner(%s,true)", (owner,))
            except InsufficientPrivilege:
                raise HTTPException(403, "Keine Schreibberechtigung für diesen Bereich.") from None
            check_quota(db, owner, 0)
            previous = db.execute(
                "SELECT * FROM files WHERE id=%s AND data_owner=%s", (identity, owner)
            ).fetchone()
            if previous:
                return verified(previous)
            check_quota(db, owner, size)
            destination = storage_target(category="data" if purpose == "user" else "app_data")
            if purpose == "task_result" or require_dedicated:
                with storage_errors():
                    dedicated(destination)
            with _publication(db, destination, identity):
                Objects(destination).put(str(identity), source, encrypt=encrypt)
                row = db.execute(
                    "INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                    (
                        identity,
                        owner,
                        user["id"],
                        name,
                        mime,
                        size,
                        digest,
                        identity,
                        destination["id"],
                        purpose,
                        saved_from,
                    ),
                ).fetchone()
                if (row is None or row["storage_target"] != destination["id"]
                        or (row["storage_key"] or str(row["id"])) != str(identity)):
                    raise HTTPException(409, "Die Datei wurde nicht am bestätigten Ziel veröffentlicht.")
                verified(row)
                event(db, owner, "file.created", {"id": str(identity)})
            return row



def personal_owner(user, *, transaction=None):
    from uuid import UUID
    from database import DataOwner
    owner = DataOwner(UUID(str(user["id"])))
    access(user, owner, True, transaction=transaction)
    return owner


def upload(client, body, previous=None):
    """Upload one text file (or a new version of `previous`) through the public route."""
    response = client.post('/api/files', files={'file': (previous['name'] if previous else 'terms.txt', body, 'text/plain')},
                           data={} if previous is None else {'replaces': previous['id'], 'expected_revision': previous['revision']})
    assert response.status_code == 200, response.text
    return response.json()
