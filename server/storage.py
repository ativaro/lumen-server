"""Pinned storage placement. External locations are deployment-allowlisted; never fall back."""

import errno
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
from contextlib import contextmanager, closing
from pathlib import Path
from uuid import uuid4

from psycopg import sql
from psycopg.errors import InsufficientPrivilege, UndefinedColumn, UndefinedTable
from psycopg.pq import TransactionStatus
from fastapi import HTTPException
from .db import connection
from .engine import cipher

def prepare_clients():
    """Pay SDK/model initialization before readiness, without reading user objects."""
    with connection() as db:
        rows = db.execute("SELECT DISTINCT t.id FROM storage_targets t JOIN storage_classes c ON c.target_id=t.id WHERE t.kind='s3'").fetchall()
    for row in rows:
        try:
            destination = target(row['id'])
            if destination['config'].get('endpoint') in origins():
                with closing(RawObjects(destination).s3()):
                    pass
        except Exception:
            # Preparation must not turn a broken optional destination into a server outage.
            logging.getLogger(__name__).warning('S3 client preparation unavailable; access will validate again.')


def roots():
    return json.loads((os.getenv("LUMEN_STORAGE_ROOTS") or "{}"))


def origins():
    return [s.strip().rstrip("/") for s in os.getenv("LUMEN_STORAGE_S3_ORIGINS", "").split(",") if s.strip()]


def target(identity=None, *, category="data"):
    selecting = identity is None
    with connection() as db:
        if identity is None:
            chosen = db.execute("SELECT target_id FROM storage_classes WHERE name=%s", (category,)).fetchone()
            if not chosen:
                raise HTTPException(409, "Bitte zuerst Speicher einrichten: " + {"data": "Drive", "photos": "Photos", "app_data": "Anwendungsdaten", "vault": "Vault", "backup": "Backups"}.get(category, category) + ".")
            identity = chosen["target_id"]
        row = db.execute("SELECT * FROM storage_targets WHERE id=%s", (identity,)).fetchone()
    if not row:
        raise HTTPException(503, "Speicherziel nicht verfügbar.")
    row["config"] = (
        json.loads(cipher().decrypt(row["config_cipher"].encode())) if row["config_cipher"] else {}
    )
    if selecting and os.getenv("LUMEN_EXTERNAL_CONTENT_ONLY") == "true":
        dedicated(row)
    return row


@contextmanager
def storage_errors():
    try:
        yield
    except HTTPException:
        raise
    except OSError as error:
        if error.errno in (errno.ENOSPC, errno.EDQUOT):
            raise HTTPException(507, "Der Zielspeicher ist voll. Es wurde keine Datei ersetzt.") from None
        raise HTTPException(503, "Speicherziel nicht erreichbar oder nicht beschreibbar.") from None
    except Exception:
        # Never expose SDK errors containing credentials, bucket URLs or server paths.
        raise HTTPException(
            503,
            "Speicherziel nicht erreichbar oder nicht beschreibbar. Verbindung und Berechtigungen prüfen.",
        ) from None


class RawObjects:
    def __init__(self, row):
        self.row, self.config = row, row["config"]

    @contextmanager
    def directory(self):
        if self.row["kind"] == "local":
            path = Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "files"
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        else:
            root = roots().get(self.config["root"])
            if not root or not root.get("marker"):
                raise HTTPException(503, "Speicherfreigabe fehlt.")
            path = Path(root["path"])
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if self.row["kind"] != "local":
                marker = os.open(".lumen-storage", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(marker, "rb") as stream:
                    if (
                        not stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
                        or stream.read(257).decode().strip() != root["marker"]
                    ):
                        raise HTTPException(
                            503,
                            "Speicherkennung fehlt oder stimmt nicht. Kein lokaler Ersatzspeicher wird verwendet.",
                        )
                name = self.row["id"]
                try:
                    os.mkdir(name, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def key(self, key):
        if not re.fullmatch(r"[a-zA-Z0-9/_.-]{1,240}", key) or ".." in key:
            raise ValueError("Invalid internal object key")
        if self.row["kind"] == "s3":
            return "/".join(filter(None, [self.config.get("prefix"), "lumen", self.row["id"], key]))
        return key if self.row["kind"] == "local" else hashlib.sha256(key.encode()).hexdigest()

    def s3(self):
        from .storage_clients import client

        if self.config["endpoint"] not in origins():
            raise HTTPException(503, "S3-Adresse ist nicht mehr freigegeben.")
        return client(self.config)

    def open(self, key, *, max_bytes=None):
        with storage_errors():
            name = self.key(key)
            if self.row["kind"] == "s3":
                from .storage_crypto import S3Stream
                from botocore.exceptions import ClientError

                client = self.s3()
                try:
                    if max_bytes is not None:
                        result = client.get_object(Bucket=self.config['bucket'], Key=name)
                        with result['Body'] as body:
                            if result['ContentLength'] > max_bytes:
                                raise HTTPException(413, 'Speicherobjekt überschreitet die Lesegrenze.')
                            data = body.read(max_bytes + 1)
                            if len(data) != result['ContentLength']:
                                raise HTTPException(409, 'Speicherobjekt ist unvollständig.')
                        client.close()
                        return io.BytesIO(data)
                    return S3Stream(client, self.config["bucket"], name)
                except ClientError as error:
                    client.close()
                    if error.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                        raise HTTPException(404, "Datei nicht erreichbar.") from None
                    raise
                except Exception:
                    client.close()
                    raise
            with self.directory() as directory:
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                except OSError as error:
                    if error.errno in (errno.ENOENT, errno.ELOOP):
                        raise HTTPException(404, "Datei nicht erreichbar.") from None
                    raise
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    os.close(fd)
                    raise HTTPException(404, "Datei nicht erreichbar.")
                if max_bytes is not None and os.fstat(fd).st_size > max_bytes:
                    os.close(fd)
                    raise HTTPException(413, 'Speicherobjekt überschreitet die Lesegrenze.')
                return os.fdopen(fd, "rb")

    def put(self, key, source):
        """Create once; an identical retry is safe. Different content is never overwritten."""
        source.seek(0)
        with storage_errors():
            name = self.key(key)
            if self.row["kind"] == "s3":
                from botocore.exceptions import ClientError

                with closing(self.s3()) as client:
                    try:
                        from .storage_multipart import put
                        put(client, self.config["bucket"], name, source)
                        return
                    except ClientError as error:
                        if error.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                            raise
            else:
                with self.directory() as directory:
                    temporary = ".upload-" + uuid4().hex
                    fd = os.open(
                        temporary,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=directory,
                    )
                    try:
                        with os.fdopen(fd, "wb") as out:
                            shutil.copyfileobj(source, out)
                            out.flush()
                            os.fsync(out.fileno())
                        try:
                            os.link(
                                temporary,
                                name,
                                src_dir_fd=directory,
                                dst_dir_fd=directory,
                                follow_symlinks=False,
                            )
                            os.fsync(directory)
                            return
                        except FileExistsError:
                            pass
                    finally:
                        os.unlink(temporary, dir_fd=directory)
            source.seek(0)
            with RawObjects.open(self, key) as existing:
                while True:
                    chunk = source.read(1024**2)
                    if existing.read(len(chunk) if chunk else 1) != chunk:
                        raise HTTPException(
                            409, "Dieses Speicherobjekt existiert bereits mit anderem Inhalt."
                        )
                    if not chunk:
                        break

    def delete(self, key):
        with storage_errors():
            if self.row["kind"] == "s3":
                with closing(self.s3()) as client:
                    client.delete_object(Bucket=self.config["bucket"], Key=self.key(key))
            else:
                with self.directory() as directory:
                    try:
                        os.unlink(self.key(key), dir_fd=directory)
                    except FileNotFoundError:
                        pass


def dedicated(row):
    if row["kind"] not in ("filesystem", "s3") or not row.get("checked_at"):
        raise HTTPException(
            409, "Bitte zuerst zusätzlichen geprüften Speicher für Vault und Sicherungen einrichten."
        )
    if row["kind"] == "filesystem":
        with RawObjects(row).directory() as fd:
            local = Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve()
            local.mkdir(parents=True, exist_ok=True, mode=0o700)
            if os.fstat(fd).st_dev == local.stat().st_dev:
                raise HTTPException(
                    409,
                    "Dieses Verzeichnis liegt auf der System-Datenpartition. Bitte ein separates Volume oder Netzwerkziel wählen.",
                )
    return row


def capacity(row):
    with connection() as db:
        used = db.execute(
            "SELECT coalesce(sum(size + CASE WHEN header IS NULL THEN 0 ELSE 48+16*greatest(1,(size+65535)/65536) END),0) n FROM storage_objects WHERE target_id=%s",
            (row["id"],),
        ).fetchone()["n"]
    result = dict(
        used=int(used),
        budget=row["budget_bytes"],
        free=None,
        total=None,
        reserve=None,
        state="ok",
        dedicated=False,
    )
    try:
        dedicated(row)
        result["dedicated"] = True
    except (HTTPException, OSError):
        pass
    if row["kind"] in ("local", "filesystem"):
        with storage_errors(), RawObjects(row).directory() as fd:
            stat = os.fstatvfs(fd)
            result.update(free=stat.f_bavail * stat.f_frsize, total=stat.f_blocks * stat.f_frsize)
            result["reserve"] = max(row["reserve_bytes"], result["total"] * row["reserve_percent"] // 100)
            if result["free"] <= result["reserve"]:
                result["state"] = "full"
            elif result["free"] < result["total"] // 5:
                result["state"] = "warning"
    if used >= row["budget_bytes"]:
        result["state"] = "full"
    elif used >= row["budget_bytes"] * 0.8 and result["state"] != "full":
        result["state"] = "warning"
    if row["kind"] == "rest":
        result["state"] = "legacy"
    return result


class Objects(RawObjects):
    def prefetch_headers(self, keys):
        keys = list(dict.fromkeys(keys))
        if not keys or len(keys) > 32:
            raise ValueError('Expected 1–32 object keys')
        with connection() as db:
            items = db.execute('SELECT key,header FROM storage_objects WHERE target_id=%s AND key=ANY(%s)',
                               (self.row['id'], keys)).fetchall()
        self._headers = dict.fromkeys(keys)
        self._headers.update((item['key'], item['header']) for item in items)

    def open(self, key, *, max_bytes=None):
        from .storage_crypto import ObjectStream, encoded_size

        missing = object()
        header = getattr(self, '_headers', {}).pop(key, missing)
        if header is missing:
            with connection() as db:
                item = db.execute(
                    "SELECT header FROM storage_objects WHERE target_id=%s AND key=%s", (self.row["id"], key)
                ).fetchone()
            header = item['header'] if item else None
        limit = encoded_size(max_bytes) if header is not None and max_bytes is not None else max_bytes
        raw = RawObjects.open(self, key) if limit is None else RawObjects.open(self, key, max_bytes=limit)
        try:
            if header is not None:
                return ObjectStream(raw, bytes(header), self.context(key))
            return raw
        except Exception:
            raw.close()
            raise HTTPException(503, "Speicherobjekt beschädigt oder Schlüssel nicht verfügbar.") from None

    def context(self, key):
        return (self.row["id"] + "/" + key).encode()

    def put(self, key, source, *, encrypt=False):
        from .storage_crypto import header, encoded_size, ObjectStream

        source.seek(0, 2)
        size = source.tell()
        source.seek(0)
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        row = target(self.row["id"])
        if os.getenv("LUMEN_EXTERNAL_CONTENT_ONLY") == "true":
            dedicated(row)
        # The session lock spans the committed reservation and object I/O; close it, never pool it.
        with connection(pooled=False) as db, storage_errors():
            # one writer per filesystem (or S3 target); sufficient for small VMs.
            resource = "s3:" + row["id"]
            if row["kind"] in ("local", "filesystem"):
                with self.directory() as fd:
                    resource = "filesystem:" + str(os.fstat(fd).st_dev)
            if not db.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) ok", (resource,)
            ).fetchone()["ok"]:
                raise HTTPException(503, "Speicher ist beschäftigt. Bitte später erneut versuchen.")
            item = db.execute(
                "SELECT * FROM storage_objects WHERE target_id=%s AND key=%s", (row["id"], key)
            ).fetchone()
            if item and (item["sha256"] != digest or item["size"] != size):
                raise HTTPException(409, "Dieses Speicherobjekt existiert bereits mit anderem Inhalt.")
            if item and encrypt and item["header"] is None:
                raise HTTPException(409, "Eine Klartextreservierung kann nicht als verschlüsseltes Objekt wiederverwendet werden.")
            if item:
                try:
                    with self.open(key) as current:
                        if hashlib.file_digest(current, "sha256").hexdigest() != digest:
                            raise HTTPException(503, "Speicherprüfung fehlgeschlagen.")
                    return
                except HTTPException as error:
                    if error.status_code != 404:
                        raise
            status = capacity(row)
            # A retry keeps its original encoding, even when the destination setting changed.
            raw = (
                (bytes(item["header"]) if item["header"] is not None else None)
                if item
                else (header(size) if row["encryption_enabled"] or encrypt else None)
            )
            needed = encoded_size(size) if raw is not None else size
            if (not item and status["used"] + needed > row["budget_bytes"]) or (
                status["free"] is not None and status["free"] - needed < status["reserve"]
            ):
                raise HTTPException(
                    507, "Speicherreserve oder Speicherbudget erreicht. Neue Schreibvorgänge sind pausiert."
                )
            if not item:
                db.execute(
                    "INSERT INTO storage_objects(target_id,key,size,sha256,header) VALUES(%s,%s,%s,%s,%s)",
                    (row["id"], key, size, digest, raw),
                )
            db.commit()  # Persist hash/salt reservation before touching object storage; session lock remains.
            encoded = (
                ObjectStream(source, raw, self.context(key), encrypt=True) if raw is not None else source
            )
            RawObjects.put(self, key, encoded)
            with self.open(key) as verify:
                if hashlib.file_digest(verify, "sha256").hexdigest() != digest:
                    raise HTTPException(503, "Speicherprüfung fehlgeschlagen.")

    def delete(self, key):
        RawObjects.delete(self, key)
        with connection() as db:
            db.execute("DELETE FROM storage_objects WHERE target_id=%s AND key=%s", (self.row["id"], key))


def _register_publication(db, target_id, key):
    if db.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("Eine aktive Veröffentlichungstransaktion ist erforderlich.")
    db.execute('INSERT INTO storage_gc(target_id,key) VALUES(%s,%s) ON CONFLICT DO NOTHING',
               (target_id, key))


@contextmanager
def _publication_lock(db, target_id, key):
    """Borrow the actor transaction; never recreate a marker lost to collection."""
    if db.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("Eine aktive Veröffentlichungstransaktion ist erforderlich.")
    role = db.execute('SELECT current_role AS role').fetchone()['role']
    with db.transaction():
        db.execute('RESET ROLE')
        pending = db.execute('SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s FOR UPDATE',
                             (target_id, key)).fetchone()
        db.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(role)))
        if not pending:
            raise HTTPException(503, "Die Übertragung wurde bereinigt. Bitte erneut versuchen.")
        yield
        db.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(role)))


def collect_deleted():
    # Only objects explicitly deleted or replaced after verification; no guessed orphan cleanup.
    with connection() as db:
        rows = db.execute(
            "SELECT target_id,key FROM storage_gc ORDER BY created FOR UPDATE SKIP LOCKED LIMIT 10"
        ).fetchall()
        references = {}
        for row in rows:
            pair = row['target_id'], row['key']
            # A publication always wins over a stale cleanup marker.
            db.execute('SAVEPOINT gc_file_reference')
            try:
                file = db.execute(
                    "SELECT 1 FROM files WHERE storage_target=%s AND coalesce(storage_key,id::text)=%s",
                    (row['target_id'], row['key']),
                ).fetchone()
            except (UndefinedTable, UndefinedColumn, InsufficientPrivilege):
                db.execute('ROLLBACK TO SAVEPOINT gc_file_reference')
                db.execute('RELEASE SAVEPOINT gc_file_reference')
                references[pair] = None
                continue
            db.execute('RELEASE SAVEPOINT gc_file_reference')
            references[pair] = bool(file)
        for row in rows:
            pair = row['target_id'], row['key']
            referenced = references[pair]
            if referenced is None:
                continue
            if not referenced:
                try:
                    Objects(target(row["target_id"])).delete(row["key"])
                except HTTPException:
                    continue
            db.execute("DELETE FROM storage_gc WHERE target_id=%s AND key=%s", (row["target_id"], row["key"]))


@contextmanager
def upload_slot():
    import tempfile

    with connection() as db:
        # The same cross-process key as the native restic endpoint's bulk uploads.
        if not db.execute("SELECT pg_try_advisory_xact_lock(86249062) ok").fetchone()["ok"]:
            raise HTTPException(503, "Eine Übertragung läuft bereits. Bitte erneut versuchen.")
        stats = os.statvfs(tempfile.gettempdir())
        if stats.f_bavail * stats.f_frsize < 136 * 1024**2:
            raise HTTPException(507, "Nicht genügend temporärer Speicher für die Übertragung.")
        yield
