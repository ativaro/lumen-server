"""Pinned storage placement. External locations are deployment-allowlisted; never fall back."""

import errno
import hashlib
import io
import json
import os
import re
import shutil
import stat
from contextlib import contextmanager, closing
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from psycopg import sql
from psycopg.errors import InsufficientPrivilege, UndefinedColumn, UndefinedTable
from psycopg.pq import TransactionStatus
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from .auth import admin_user
from .db import connection
from .engine import cipher

router = APIRouter(prefix="/api/storage")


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
        import boto3
        from botocore.config import Config

        if self.config["endpoint"] not in origins():
            raise HTTPException(503, "S3-Adresse ist nicht mehr freigegeben.")
        return boto3.client(
            "s3",
            endpoint_url=self.config["endpoint"],
            region_name=self.config["region"],
            aws_access_key_id=self.config["access_key"],
            aws_secret_access_key=self.config["secret_key"],
            config=Config(
                connect_timeout=5,
                read_timeout=30,
                retries={"max_attempts": 2},
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
            ),
        )

    def open(self, key):
        with storage_errors():
            name = self.key(key)
            if self.row["kind"] == "s3":
                from .storage_crypto import S3Stream
                from botocore.exceptions import ClientError

                client = self.s3()
                try:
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
    def open(self, key):
        from .storage_crypto import ObjectStream

        with connection() as db:
            item = db.execute(
                "SELECT header FROM storage_objects WHERE target_id=%s AND key=%s", (self.row["id"], key)
            ).fetchone()
        raw = RawObjects.open(self, key)
        try:
            if item and item["header"] is not None:
                return ObjectStream(raw, bytes(item["header"]), self.context(key))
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
        with connection() as db, storage_errors():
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


def probe(row):
    if row["kind"] == "rest":
        with storage_errors():
            # A missing repository config is the read-only REST probe. GET / is unsupported.
            url = os.getenv("LUMEN_REST_URL", "http://127.0.0.1:18673").rstrip("/")
            response = httpx.get(url + "/lumen-check-" + uuid4().hex + "/config", timeout=5)
            if response.status_code != 404:
                raise HTTPException(503, "Der Sicherungsdienst hat keine gültige Antwort geliefert.")
        return
    store = RawObjects(row)
    key, content = "probe-" + uuid4().hex, os.urandom(32)
    store.put(key, io.BytesIO(content))
    try:
        with store.open(key) as stream:
            if stream.read(33) != content:
                raise HTTPException(503, "Die Speicherprüfung hat abweichende Daten gelesen.")
        try:
            store.put(key, io.BytesIO(b"different"))
        except HTTPException as error:
            if error.status_code != 409:
                raise
        else:
            raise HTTPException(503, "Das Ziel unterstützt keinen sicheren Schutz vor Überschreiben.")
    finally:
        store.delete(key)


class NewTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["filesystem", "s3"]
    root: str = Field(default="", max_length=80)
    endpoint: str = Field(default="", max_length=500)
    bucket: str = Field(default="", max_length=63)
    prefix: str = Field(default="", max_length=120, pattern=r"^[a-zA-Z0-9/_-]*$")
    region: str = Field(default="us-east-1", min_length=1, max_length=80)
    access_key: SecretStr = Field(default=SecretStr(""), max_length=256)
    secret_key: SecretStr = Field(default=SecretStr(""), max_length=512)


@router.get("")
def settings(user=Depends(admin_user)):
    with connection() as db:
        targets = db.execute(
            "SELECT id,name,kind,checked_at,budget_bytes,reserve_bytes,reserve_percent,encryption_enabled FROM storage_targets ORDER BY created"
        ).fetchall()
        classes = {r["name"]: r["target_id"] for r in db.execute("SELECT * FROM storage_classes")}
        for row in targets:
            row["files"] = db.execute(
                "SELECT count(*) AS n FROM files WHERE storage_target=%s", (row["id"],)
            ).fetchone()["n"]
            row["devices"] = db.execute(
                "SELECT count(*) AS n FROM devices WHERE backup_target=%s", (row["id"],)
            ).fetchone()["n"]
    for row in targets:
        try:
            row["capacity"] = capacity(target(row["id"]))
        except HTTPException:
            row["capacity"] = {"state": "unavailable", "dedicated": False}
    return {
        "targets": targets,
        "classes": classes,
        "roots": [{"id": k, "name": v.get("title", k)} for k, v in roots().items()],
        "origins": origins(),
        "external_only": os.getenv("LUMEN_EXTERNAL_CONTENT_ONLY") == "true",
    }


@router.post("/targets")
def create(body: NewTarget, user=Depends(admin_user)):
    config = body.model_dump(exclude={"name", "kind", "access_key", "secret_key"})
    if body.kind == "filesystem":
        if body.root not in roots():
            raise HTTPException(400, "Dieses Verzeichnis ist nicht für Lumen freigegeben.")
        config = {"root": body.root}
    else:
        endpoint = urlsplit(body.endpoint)
        if (
            body.endpoint not in origins()
            or endpoint.scheme not in ("https", "http")
            or not endpoint.hostname
            or endpoint.username
            or endpoint.password
            or endpoint.path
            or endpoint.query
            or endpoint.fragment
        ):
            raise HTTPException(400, "Eine freigegebene S3-Adresse ohne Pfad ist erforderlich.")
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", body.bucket)
            or not body.access_key.get_secret_value()
            or not body.secret_key.get_secret_value()
        ):
            raise HTTPException(400, "Bucket und beide Zugangsschlüssel sind erforderlich.")
        config.update(
            access_key=body.access_key.get_secret_value(), secret_key=body.secret_key.get_secret_value()
        )
    if not body.name.strip():
        raise HTTPException(400, "Ein Name ist erforderlich.")
    row = {"id": str(uuid4()), "kind": body.kind, "config": config}
    probe(row)
    with connection() as db:
        db.execute(
            "INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at) VALUES (%s,%s,%s,%s,now())",
            (row["id"], body.name.strip(), body.kind, cipher().encrypt(json.dumps(config).encode()).decode()),
        )
    return {"id": row["id"]}


@router.post("/targets/{identity}/check")
def check(identity: str, user=Depends(admin_user)):
    probe(target(identity))
    with connection() as db:
        db.execute("UPDATE storage_targets SET checked_at=now() WHERE id=%s", (identity,))
    return {"ok": True}


class Selection(BaseModel):
    target_id: str = Field(min_length=1, max_length=80)


@router.put("/classes/{category}")
def assign(
    category: Literal["data", "photos", "app_data", "backup", "vault"], body: Selection, user=Depends(admin_user)
):
    row = target(body.target_id)
    if row["kind"] == ("rest" if category != "backup" else "local"):
        raise HTTPException(400, "Dieses lokale Ziel gehört zur anderen Speicherklasse.")
    if category in ("photos", "vault", "backup") or os.getenv("LUMEN_EXTERNAL_CONTENT_ONLY") == "true":
        dedicated(row)
    probe(row)
    with connection() as db:
        db.execute(
            "INSERT INTO storage_classes(name,target_id) VALUES(%s,%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",
            (category, row["id"]),
        )
    return {"ok": True}


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access_key: SecretStr = Field(min_length=1, max_length=256)
    secret_key: SecretStr = Field(min_length=1, max_length=512)


@router.put("/targets/{identity}/credentials")
def rotate_credentials(identity: str, body: Credentials, user=Depends(admin_user)):
    row = target(identity)
    if row["kind"] != "s3":
        raise HTTPException(400, "Nur S3-Ziele verwenden diese Zugangsschlüssel.")
    row["config"].update(
        access_key=body.access_key.get_secret_value(), secret_key=body.secret_key.get_secret_value()
    )
    probe(row)
    with connection() as db:
        db.execute(
            "UPDATE storage_targets SET config_cipher=%s,checked_at=now() WHERE id=%s",
            (cipher().encrypt(json.dumps(row["config"]).encode()).decode(), identity),
        )
    return {"ok": True}


class Limits(BaseModel):
    budget_bytes: int = Field(ge=1048576, le=2**53 - 1)
    reserve_bytes: int = Field(ge=0, le=2**53 - 1)
    reserve_percent: int = Field(ge=0, le=90)


class TargetEdit(Limits):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    encryption_enabled: bool = Field(strict=True)
    credentials: Credentials | None = None


@router.get("/targets/{identity}")
def target_details(identity: str, user=Depends(admin_user)):
    row = target(identity)
    # Explicit allowlist: never return credentials or the encrypted configuration.
    return {key: row["config"].get(key, "") for key in ("endpoint", "bucket", "prefix", "region", "root")}


@router.put("/targets/{identity}")
def edit_target(identity: str, body: TargetEdit, user=Depends(admin_user)):
    row = target(identity)
    if not body.name.strip():
        raise HTTPException(400, "Ein Name ist erforderlich.")
    if row["kind"] == "rest":
        raise HTTPException(400, "Dieses frühere Sicherungsziel ist nur für Wiederherstellungen verfügbar.")
    config_cipher = None
    if body.credentials:
        if row["kind"] != "s3":
            raise HTTPException(400, "Nur S3-Ziele verwenden diese Zugangsschlüssel.")
        row["config"].update(
            access_key=body.credentials.access_key.get_secret_value(),
            secret_key=body.credentials.secret_key.get_secret_value(),
        )
        probe(row)
        config_cipher = cipher().encrypt(json.dumps(row["config"]).encode()).decode()
    with connection() as db:
        db.execute(
            """UPDATE storage_targets SET name=%s,budget_bytes=%s,reserve_bytes=%s,
            reserve_percent=%s,encryption_enabled=%s,config_cipher=COALESCE(%s,config_cipher),
            checked_at=CASE WHEN %s THEN now() ELSE checked_at END WHERE id=%s""",
            (body.name.strip(), body.budget_bytes, body.reserve_bytes, body.reserve_percent,
             body.encryption_enabled, config_cipher, config_cipher is not None, identity),
        )
    return {"ok": True}


@router.put("/targets/{identity}/limits")
def limits(identity: str, body: Limits, user=Depends(admin_user)):
    target(identity)
    with connection() as db:
        db.execute(
            "UPDATE storage_targets SET budget_bytes=%s,reserve_bytes=%s,reserve_percent=%s WHERE id=%s",
            (body.budget_bytes, body.reserve_bytes, body.reserve_percent, identity),
        )
    return {"ok": True}


@router.get("/encryption-pending")
def encryption_pending(user=Depends(admin_user)):
    with connection() as db:
        return db.execute(
            "SELECT f.id,f.name,f.size FROM files f JOIN storage_objects o ON o.target_id=f.storage_target AND o.key=coalesce(f.storage_key,f.id::text) WHERE o.header IS NULL ORDER BY f.created LIMIT 200"
        ).fetchall()


@router.post("/encrypt/{identity}")
def encrypt_existing(identity: UUID, user=Depends(admin_user)):
    with connection() as db:
        row = db.execute(
            "SELECT id,storage_target,coalesce(storage_key,id::text) object_key,sha256 FROM files WHERE id=%s FOR UPDATE",
            (identity,),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Datei nicht erreichbar.")
        item = db.execute(
            "SELECT header FROM storage_objects WHERE target_id=%s AND key=%s",
            (row["storage_target"], row["object_key"]),
        ).fetchone()
        if item and item["header"] is not None:
            return {"ok": True, "already": True}
        store = Objects(target(row["storage_target"]))
        key = "encrypted-" + str(identity)
        with store.open(row["object_key"]) as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != row["sha256"]:
                raise HTTPException(409, "Quellfassung beschädigt. Keine Daten entfernt.")
            source.seek(0)
            store.put(key, source, encrypt=True)
        with store.open(key) as check:
            if hashlib.file_digest(check, "sha256").hexdigest() != row["sha256"]:
                raise HTTPException(503, "Übertragung nicht bestätigt. Quellfassung bleibt erhalten.")
        db.execute("UPDATE files SET storage_key=%s WHERE id=%s", (key, identity))
        db.execute(
            "INSERT INTO storage_gc(target_id,key) VALUES(%s,%s) ON CONFLICT DO NOTHING",
            (row["storage_target"], row["object_key"]),
        )
    return {"ok": True}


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


def _code_reference(db, target_id, key):
    references = _code_references(db, [(target_id, key)])
    return None if references is None else references[(target_id, key)]


def _code_references(db, keys):
    """True/False is conclusive only with complete visibility and known identities."""
    from psycopg.types.json import Jsonb

    if len(keys) > 10:
        raise ValueError("At most ten locked collection candidates are supported.")
    if not keys:
        return {}
    try:
        with db.transaction():
            visible = db.execute("""SELECT count(*)=4 AND bool_and(
                c.relkind IN ('r','p') AND has_table_privilege(c.oid,'SELECT') AND
                (NOT c.relrowsecurity OR r.rolsuper OR r.rolbypassrls OR
                 (c.relowner=r.oid AND NOT c.relforcerowsecurity))) AS ok
                FROM pg_class c JOIN pg_roles r ON r.rolname=current_user
                WHERE c.oid IN ('files'::regclass,'code_project_repos'::regclass,
                               'code_project_runs'::regclass,'storage_targets'::regclass)""").fetchone()
            if not visible['ok']:
                return None
            # Validate every descriptor once, while all candidate marker locks remain held.
            references = db.execute("""WITH descriptors AS (
                SELECT snapshot AS value FROM code_project_repos
                UNION ALL SELECT base_snapshot FROM code_project_runs
                UNION ALL SELECT result_snapshot FROM code_project_runs WHERE result_snapshot IS NOT NULL
                UNION ALL SELECT manual_snapshot FROM code_project_runs WHERE manual_snapshot IS NOT NULL
            ) SELECT p.target_id,p.key,
                coalesce(bool_or(jsonb_typeof(value) IS DISTINCT FROM 'object'
                  OR jsonb_typeof(value->'storage_target') IS DISTINCT FROM 'string'
                  OR jsonb_typeof(value->'object_key') IS DISTINCT FROM 'string'
                  OR t.id IS NULL OR t.id=''
                  OR NOT coalesce(value->>'object_key' ~ '^[a-zA-Z0-9/_.-]{1,240}$'
                                  AND position('..' in value->>'object_key')=0,false)),false) AS unknown
                FROM descriptors LEFT JOIN storage_targets t ON t.id=value->>'storage_target'
                LEFT JOIN jsonb_to_recordset(%s) AS p(target_id text,key text)
                  ON p.target_id=value->>'storage_target' AND p.key=value->>'object_key'
                GROUP BY p.target_id,p.key""",
                (Jsonb([dict(target_id=target_id, key=key) for target_id, key in keys]),)).fetchall()
            if any(reference['unknown'] for reference in references):
                return None
            live = {(reference['target_id'], reference['key']) for reference in references}
            return {pair: pair in live for pair in keys}
    except (UndefinedTable, UndefinedColumn, InsufficientPrivilege):
        return None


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
        code = _code_references(db, [pair for pair, reference in references.items() if reference is False])
        for row in rows:
            pair = row['target_id'], row['key']
            referenced = references[pair]
            if referenced is False:
                referenced = None if code is None else code[pair]
            if referenced is None:
                continue
            if not referenced:
                try:
                    Objects(target(row["target_id"])).delete(row["key"])
                except HTTPException:
                    continue
            db.execute("DELETE FROM storage_gc WHERE target_id=%s AND key=%s", (row["target_id"], row["key"]))


@contextmanager
def upload_slot(*, backup_lock=False):
    import tempfile

    with connection() as db:
        # Restic renews its lock separately; reserve one bounded metadata upload alongside bulk data.
        if not db.execute(
            "SELECT pg_try_advisory_xact_lock(%s) ok", (86249063 if backup_lock else 86249062,)
        ).fetchone()["ok"]:
            raise HTTPException(503, "Eine Übertragung läuft bereits. Bitte erneut versuchen.")
        stats = os.statvfs(tempfile.gettempdir())
        if stats.f_bavail * stats.f_frsize < (4096 if backup_lock else 136 * 1024**2):
            raise HTTPException(507, "Nicht genügend temporärer Speicher für die Übertragung.")
        yield


class EncryptionChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)


@router.put("/targets/{identity}/encryption")
def encryption_choice(identity: str, body: EncryptionChoice, user=Depends(admin_user)):
    row = target(identity)
    if row["kind"] == "rest":
        raise HTTPException(400, "Restic verwaltet die Verschlüsselung dieses Ziels selbst.")
    with connection() as db:
        db.execute("UPDATE storage_targets SET encryption_enabled=%s WHERE id=%s", (body.enabled, identity))
    return {"ok": True}
