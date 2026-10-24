"""Explicit, receipt-backed migration of a saved desktop binding; no storage selector."""

import hashlib
import json
from uuid import UUID, uuid5
from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb
from psycopg.errors import UniqueViolation
from . import files, drive_folders, drive_uploads
from .content import access, event
from .db import connection
from .devices import device_user, require

router = APIRouter(prefix="/migrations")


class Pending(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    transfer_id: UUID | None = None
    body: drive_uploads.Upload


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    binding_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    legacy_target: UUID  # Equality assertion for a saved binding, never target selection.
    folder: UUID
    adopt: bool = False
    new_name: str | None = Field(default=None, min_length=1, max_length=200)
    files: list[UUID] = Field(max_length=10000)
    folders: list[UUID] = Field(max_length=10000)
    uploads: list[Pending] = Field(max_length=128)


class Apply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: Plan
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


def digest(value):
    return hashlib.sha256(
        json.dumps(jsonable_encoder(value), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def receipt(db, identity, user):
    return db.execute(
        "SELECT * FROM drive_binding_receipts WHERE id=%s AND user_id=%s AND device_id=%s",
        (identity, user["id"], user["device_id"]),
    ).fetchone()


def check(user):
    require(user, "drive")
    if user.get("device_kind") == "mobile":
        raise HTTPException(403, "Nur für vorhandene Desktop-Bindungen.")


def migration_lock(db, identity):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", ("drive-migration:" + str(identity),))


def validate_upload(db, user, identity, fingerprint):
    if "device_id" not in user:
        return
    row = db.execute(
        """SELECT item->>'approved_upload_fingerprint' fingerprint
        FROM drive_binding_receipts r, jsonb_array_elements(coalesce(r.result->'uploads','[]'::jsonb)) item
        WHERE r.user_id=%s AND r.device_id=%s AND item->>'id'=%s
        AND item ? 'approved_upload_fingerprint' ORDER BY r.created DESC LIMIT 1""",
        (user["id"], user["device_id"], str(identity)),
    ).fetchone()
    if row and row["fingerprint"] != fingerprint:
        raise HTTPException(
            409,
            "Diese Übertragung wurde ausdrücklich einem Ordner zugeordnet. Den bestätigten Umstellungsstand verwenden.",
        )


def legacy_upload_scope(body):
    """Read saved transport metadata only; never turn it into a destination."""
    extra = body.model_extra or {}
    if set(extra) - {"workspace", "workspace_id"}:
        raise HTTPException(422, "Unbekannte alte Übertragungsfelder.")
    try:
        scopes = {UUID(str(value)) for value in extra.values() if value is not None}
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, "Ungültige ursprüngliche Übertragungskennung.") from None
    if len(scopes) > 1:
        raise HTTPException(409, "Widersprüchliche ursprüngliche Übertragungskennungen.")
    return next(iter(scopes), None)


def members(db, owner):
    return db.execute("SELECT user_id,role FROM lumen_data_members(%s) ORDER BY user_id", (owner,)).fetchall()


def resume_proof(db, row):
    return digest([str(row["data_owner"]), row["metadata"], row["size"], members(db, row["data_owner"])])


def completed_upload(db, row):
    """An uncertain old finish keeps its original file ID and fingerprint."""
    saved = db.execute("SELECT * FROM files WHERE id=%s", (row["id"],)).fetchone()
    if saved is None:
        return None
    meta = row["metadata"]
    old = legacy_upload_scope(drive_uploads.Upload.model_validate({k:v for k,v in meta.items() if k != "request_id"}))
    fingerprints = {hashlib.sha256(json.dumps([str(owner),meta["name"],str(meta.get("folder")),
        str(meta.get("replaces")),meta.get("revision"),meta["sha256"]]).encode()).hexdigest()
        for owner in (row["data_owner"], old) if owner is not None}
    if (saved["data_owner"] != row["data_owner"] or saved["purpose"] != "user" or not saved["current"]
            or saved["trashed"] or saved["sha256"] != meta["sha256"] or saved["size"] != row["size"]
            or saved["name"] != meta["name"] or saved["upload_fingerprint"] not in fingerprints):
        raise HTTPException(409, "Das ursprüngliche Upload-Receipt wurde verändert. Keine neue Datei erstellt.")
    return saved


def authorize_resume(db, row, user):
    """A saved old body is usable only under an explicit, current-device approval."""
    check(user)
    current = db.execute("SELECT * FROM lumen_drive_migration_upload(%s,%s)",
                         (row["id"],user["device_id"])).fetchone()
    if not current or (current["metadata"],current["data_owner"]) != (row["metadata"],row["data_owner"]):
        raise HTTPException(403, "Die ursprüngliche Gerätefreigabe ist nicht mehr verfügbar.")
    access(user, row["data_owner"], True)
    db.execute("SELECT lumen_lock_data_owner(%s,true)", (row["data_owner"],))
    files.upload_access(db, row["data_owner"],
                        folder=UUID(row["metadata"]["folder"]) if row["metadata"].get("folder") else None,
                        replaces=UUID(row["metadata"]["replaces"]) if row["metadata"].get("replaces") else None)
    approved = db.execute(
        """SELECT 1 FROM drive_binding_receipts WHERE user_id=%s AND device_id=%s
        AND result->'resume_upload'->>'id'=%s AND result->'resume_upload'->>'proof'=%s LIMIT 1""",
        (user["id"], user["device_id"], str(row["id"]), resume_proof(db, row)),
    ).fetchone()
    if not approved:
        raise HTTPException(409, "Diese alte Übertragung zuerst mit aktueller Vorschau ausdrücklich fortsetzen.")


def validate_legacy_root(db, target):
    if db.execute("""SELECT 1 FROM drive_binding_receipts r JOIN file_folders f
        ON f.id=(r.result->'folder'->>'id')::uuid WHERE f.data_owner=%s
        AND r.result->>'applied'='true' LIMIT 1""", (target,)).fetchone():
        raise HTTPException(
            409,
            "Die ursprüngliche Gesamtablage wurde einem Ordner zugeordnet. Diese ausstehende Übertragung zuerst in der Drive-Umstellung prüfen und bestätigen.",
        )


def inspect(db, body, user):
    """All rows derive their ACL from concrete resources; the legacy ID only checks it."""
    if len(set(body.files)) != len(body.files) or len(set(body.folders)) != len(body.folders):
        raise HTTPException(422, "Doppelte Ressourcen in der Vorschau.")
    if len({u.request_id for u in body.uploads}) != len(body.uploads):
        raise HTTPException(422, "Doppelte Übertragungskennung.")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(body.legacy_target),))
    source_files = db.execute(
        "SELECT * FROM files WHERE id=ANY(%s) AND purpose='user' AND current AND NOT trashed", (body.files,)
    ).fetchall()
    source_dirs = db.execute(
        "SELECT * FROM file_folders WHERE id=ANY(%s) AND NOT trashed", (body.folders,)
    ).fetchall()
    if len(source_files) != len(body.files) or len(source_dirs) != len(body.folders):
        raise HTTPException(
            409, "Eine Originaldatei oder ein Ordner ist nicht mehr verfügbar. Vorschau erneut prüfen."
        )
    targets = {r["data_owner"] for r in [*source_files, *source_dirs]}
    destination = db.execute(
        "SELECT * FROM file_folders WHERE id=%s AND NOT trashed", (body.folder,)
    ).fetchone()
    if destination:
        targets.add(destination["data_owner"])
        if body.new_name is not None:
            raise HTTPException(409, "Die neue Ordnerkennung ist bereits vergeben.")
    elif body.new_name is None:
        raise HTTPException(404, "Zielordner nicht verfügbar.")
    # Existing upload receipts may be the only surviving concrete source.
    upload_rows = []
    for item in body.uploads:
        key = item.transfer_id or drive_uploads.identity(user, body.legacy_target, item.request_id)
        row = db.execute(
            "SELECT * FROM lumen_drive_migration_upload(%s,%s)", (key, user["device_id"])
        ).fetchone()
        completed = db.execute("SELECT * FROM files WHERE id=%s", (key,)).fetchone()
        if item.transfer_id is not None and not row:
            raise HTTPException(409, "Die bestätigte Originalübertragung ist nicht mehr verfügbar.")
        if row:
            targets.add(row["data_owner"])
        if completed:
            targets.add(completed["data_owner"])
        upload_rows.append((item, key, row, completed))
    if not targets:
        raise HTTPException(409, "Die ursprüngliche Freigabe ist nicht mehr belegbar. Bitte einen bestehenden freigegebenen Zielordner ausdrücklich wählen.")
    if len(targets) != 1:
        raise HTTPException(
            409, "Das Ziel hat andere Freigaben als die ursprünglichen Dateien. Keine Umleitung erfolgt."
        )
    target = next(iter(targets))
    access(user, target, True)
    db.execute("SELECT lumen_lock_data_owner(%s,true)", (target,))
    tree = drive_folders.tree(db, target)
    if body.new_name is not None:
        name = files.FolderName(name=body.new_name).name
        if len(tree) >= 10000:
            raise HTTPException(413, "Zu viele Drive-Ordner.")
        if any(r["parent_id"] is None and not r["trashed"] and r["name"] == name for r in tree.values()):
            raise HTTPException(
                409, "Dieser Ordnername existiert bereits. Vorhandenen leeren Ordner auswählen."
            )
        destination = dict(id=body.folder, name=name, parent_id=None, trashed=False, revision=1)
    elif not body.adopt:
        if db.execute(
            "SELECT 1 FROM files WHERE folder_id=%s AND current AND NOT trashed AND purpose='user'",
            (body.folder,),
        ).fetchone() or any(r["parent_id"] == body.folder and not r["trashed"] for r in tree.values()):
            raise HTTPException(
                409, "Der Zielordner ist nicht leer. Bestehende Inhalte werden nicht zusammengeführt."
            )
    if body.adopt and body.new_name is not None:
        raise HTTPException(422, "Zur Übernahme einen bestehenden Zielordner wählen.")
    selected = set(body.folders)
    boundaries = {None, body.folder} if body.adopt else {None}
    top_dirs = [r for r in source_dirs if r["parent_id"] in boundaries]
    moving_dirs = [r for r in top_dirs if r["parent_id"] is None]
    if any(r["parent_id"] not in boundaries and r["parent_id"] not in selected for r in source_dirs):
        raise HTTPException(409, "Ein Originalordner wurde verschoben. Bitte seine Zuordnung zuerst prüfen.")
    descendants = {r["id"] for r in top_dirs}
    while True:
        more = {r["id"] for r in tree.values() if not r["trashed"] and r["parent_id"] in descendants}
        if more <= descendants:
            break
        descendants |= more
    if body.folder in descendants:
        raise HTTPException(
            409,
            "Der Zielordner gehört selbst zum bisherigen Abgleich. Bitte einen neuen oder anderen leeren Ordner wählen.",
        )
    candidate = {
        **tree,
        body.folder: destination,
        **{r["id"]: dict(r, parent_id=body.folder) for r in top_dirs},
    }
    for key in descendants:
        drive_folders.parent(candidate, key, candidate[key]["parent_id"])
    uploads = []
    for item, key, row, completed in upload_rows:
        meta = dict(item.body.model_dump(mode="json"), request_id=str(item.request_id))
        legacy = legacy_upload_scope(item.body)
        if legacy is not None and legacy != body.legacy_target:
            raise HTTPException(
                409, "Eine ausstehende Übertragung gehört zu einem anderen ursprünglichen Ziel."
            )
        if row and row["metadata"] != meta:
            raise HTTPException(409, "Der gespeicherte Upload-Body stimmt nicht mit dem Server überein.")
        fingerprint = hashlib.sha256(
            json.dumps(
                [
                    str(target),
                    item.body.name,
                    str(item.body.folder),
                    str(item.body.replaces),
                    item.body.revision,
                    item.body.sha256,
                ]
            ).encode()
        ).hexdigest()
        if completed:
            if (
                completed["data_owner"] != target
                or completed["purpose"] != "user"
                or not completed["current"]
                or completed["trashed"]
                or completed["upload_fingerprint"] not in {
                    fingerprint,
                    hashlib.sha256(json.dumps([str(body.legacy_target), item.body.name,
                        str(item.body.folder), str(item.body.replaces), item.body.revision,
                        item.body.sha256]).encode()).hexdigest(),
                }
            ):
                raise HTTPException(
                    409,
                    "Ein Upload-Receipt wurde inzwischen verändert. Original und Warteschlange zuerst prüfen.",
                )
            state = "completed"
            if completed["id"] not in {r["id"] for r in source_files}:
                source_files.append(completed)
        elif row:
            state = "uploading"
        else:
            state = "not_started"
        replacement_revision = None
        if state == "not_started" and item.body.replaces:
            previous = db.execute(
                "SELECT * FROM files WHERE id=%s AND current AND NOT trashed", (item.body.replaces,)
            ).fetchone()
            if not previous or previous["data_owner"] != target:
                raise HTTPException(
                    409, "Die zu ersetzende Datei wurde geändert. Upload-Konflikt zuerst lösen."
                )
            if previous["revision"] != item.body.revision:
                proof = db.execute(
                    """SELECT 1 FROM drive_binding_receipts r,
                    jsonb_array_elements(coalesce(r.result->'files','[]'::jsonb)) f
                    WHERE r.user_id=%s AND f->>'id'=%s AND (f->>'revision')::bigint=%s
                    AND f->>'folder_id'=%s AND f->>'sha256'=%s LIMIT 1""",
                    (
                        user["id"],
                        str(previous["id"]),
                        previous["revision"],
                        str(body.folder),
                        previous["sha256"],
                    ),
                ).fetchone()
                if not body.adopt or previous["revision"] != item.body.revision + 1 or not proof:
                    raise HTTPException(
                        409, "Die zu ersetzende Datei wurde geändert. Upload-Konflikt zuerst lösen."
                    )
                replacement_revision = previous["revision"]
        if item.body.folder is not None and item.body.folder not in descendants:
            raise HTTPException(409, "Ein Upload verweist auf einen Ordner außerhalb des gezeigten Bestands.")
        uploads.append(
            dict(
                request_id=item.request_id,
                id=key,
                state=state,
                offset=row["received"] if row else 0,
                file=files.public_file(completed) if completed else None,
                replacement_revision=replacement_revision,
            )
        )
    if any(r["folder_id"] not in boundaries and r["folder_id"] not in descendants for r in source_files):
        raise HTTPException(
            409, "Eine Originaldatei wurde aus dem bisherigen Ordner verschoben. Zuordnung zuerst prüfen."
        )
    nested = db.execute(
        "SELECT * FROM files WHERE folder_id=ANY(%s) AND purpose='user' AND current AND NOT trashed ORDER BY id LIMIT 10001",
        (list(descendants),),
    ).fetchall()
    affected = {r["id"]: r for r in [*source_files, *nested]}
    if len(affected) > 10000:
        raise HTTPException(413, "Zu viele Dateien für eine einzelne Umstellung.")
    if body.adopt:
        current_ids = {
            r["id"]
            for r in db.execute(
                "SELECT id FROM files WHERE (folder_id=%s OR folder_id=ANY(%s)) AND purpose='user' AND current AND NOT trashed",
                (body.folder, list(descendants)),
            ).fetchall()
        }
        if not current_ids <= set(affected) or any(
            r["parent_id"] == body.folder and not r["trashed"] and r["id"] not in selected
            for r in tree.values()
        ):
            raise HTTPException(
                409,
                "Der bestehende Zielordner stimmt nicht mit den Originalen überein. Keine automatische Zusammenführung.",
            )
    top_files = [r for r in source_files if r["folder_id"] is None]
    if (top_files or moving_dirs) and db.execute(
        "SELECT lumen_drive_migration_busy(%s,%s) busy", (target, [r[1] for r in upload_rows])
    ).fetchone()["busy"]:
        raise HTTPException(
            409,
            "Eine ursprüngliche Dateiübertragung läuft noch, möglicherweise auf einem anderen Gerät. Dort zuerst abschließen oder ausdrücklich abbrechen; danach eine neue Vorschau prüfen.",
        )
    names = [
        r["name"].casefold()
        for r in [*top_dirs, *(r for r in affected.values() if r["folder_id"] in boundaries)]
    ]
    if len(names) != len(set(names)):
        raise HTTPException(
            409, "Mehrere Originale tragen denselben Namen. Vor der Umstellung einzeln prüfen."
        )
    moving_tree = {r["id"] for r in moving_dirs}
    while True:
        more = {r["id"] for r in tree.values() if not r["trashed"] and r["parent_id"] in moving_tree}
        if more <= moving_tree:
            break
        moving_tree |= more
    moving = dict(
        folders=sorted(moving_tree),
        files=sorted(
            r["id"] for r in affected.values() if r["folder_id"] is None or r["folder_id"] in moving_tree
        ),
    )
    result = dict(
        folder=files.public_file(destination),
        files=[files.public_file(affected[k]) for k in sorted(affected)],
        folders=[files.public_file(tree[k]) for k in sorted(descendants)],
        uploads=uploads,
        adopt=body.adopt,
        moving=moving,
        ready=all(r["state"] != "uploading" for r in uploads),
    )
    # Include current recipients in consent verification, without exposing their identities.
    grants = members(db, target)
    result["fingerprint"] = digest(
        [user["id"], user["device_id"], body.model_dump(mode="json"), result, grants]
    )
    return result, target, top_files, moving_dirs


@router.post("/preview")
def preview(body: Plan, user=Depends(device_user)):
    check(user)
    with connection(user["id"]) as db:
        return inspect(db, body, user)[0]


@router.post("/uploads/{key}/resume")
def resume_upload(key: UUID, body: Apply, user=Depends(device_user)):
    check(user)
    with drive_uploads.session(key, user, destination_write=False) as (_, row), connection(user["id"]) as db:
        view = inspect(db, body.plan, user)[0]
        match = next((item for item in view["uploads"] if item["id"] == key), None)
        if (not match or match["state"] not in ("uploading", "completed") or view["fingerprint"] != body.fingerprint):
            raise HTTPException(409, "Originalübertragung oder Vorschau geändert. Erneut prüfen.")
        identity = uuid5(key, "resume:" + body.fingerprint)
        result = dict(resume_upload=dict(id=str(key), proof=resume_proof(db, row)),
                      upload=drive_uploads.result(row))
        db.execute("""INSERT INTO drive_binding_receipts(id,user_id,device_id,fingerprint,request,result)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING""",
            (identity,user["id"],user["device_id"],body.fingerprint,
             Jsonb(body.plan.model_dump(mode="json")),Jsonb(jsonable_encoder(result))))
        authorize_resume(db, row, user)
        return {"upload": drive_uploads.result(row)}


@router.get("/{identity}")
def status(identity: UUID, user=Depends(device_user)):
    check(user)
    with connection(user["id"]) as db:
        migration_lock(db, identity)
        row = receipt(db, identity, user)
        if not row:
            raise HTTPException(404, "Keine bestätigte Umstellung vorhanden.")
        return row["result"]


@router.delete("/{identity}")
def cancel(identity: UUID, user=Depends(device_user)):
    check(user)
    with connection(user["id"]) as db:
        migration_lock(db, identity)
        row = receipt(db, identity, user)
        if row:
            return row["result"]
        result = dict(cancelled=True)
        db.execute(
            "INSERT INTO drive_binding_receipts(id,user_id,device_id,result) VALUES(%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id",
            (identity, user["id"], user["device_id"], Jsonb(result)),
        ).fetchone()
        if not receipt(db, identity, user):
            raise HTTPException(409, "Umstellungskennung bereits vergeben.")
        return result


@router.post("/{identity}")
def apply(identity: UUID, body: Apply, user=Depends(device_user)):
    check(user)
    try:
        with connection(user["id"]) as db:
            migration_lock(db, identity)
            prior = receipt(db, identity, user)
            if prior:
                if prior["fingerprint"] != body.fingerprint or prior["request"] != body.plan.model_dump(
                    mode="json"
                ):
                    raise HTTPException(
                        409, "Diese Umstellungskennung ist bereits anders verwendet oder abgebrochen."
                    )
                return prior["result"]
            # Same lock order as upload begin/finish; no racing operation can become ambiguous.
            for item in sorted(body.plan.uploads, key=lambda r: str(r.request_id)):
                db.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,1))",
                    (f"drive-request:{user['device_id']}:{item.request_id}",),
                )
                key = item.transfer_id or drive_uploads.identity(user, body.plan.legacy_target, item.request_id)
                if (
                    not db.execute(
                        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) locked", (str(key),)
                    ).fetchone()["locked"]
                    or not db.execute(
                        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) locked",
                        ("file-upload:" + str(key),),
                    ).fetchone()["locked"]
                ):
                    raise HTTPException(409, "Eine Übertragung läuft noch. Erst ihren Abschluss klären.")
            result, target, top_files, top_dirs = inspect(db, body.plan, user)
            if not result["ready"] or result["fingerprint"] != body.fingerprint:
                raise HTTPException(
                    409, "Bestand, Freigaben oder Übertragungen geändert. Neue Vorschau erforderlich."
                )
            if body.plan.new_name is not None:
                db.execute(
                    "INSERT INTO file_folders(id,data_owner,name) VALUES(%s,%s,%s)",
                    (body.plan.folder, target, result["folder"]["name"]),
                )
                event(db, target, "folder.created", {"id": str(body.plan.folder)})
            changed_dirs = []
            changed_files = []
            for row in top_dirs:
                changed = db.execute(
                    "UPDATE file_folders SET parent_id=%s,revision=revision+1 WHERE id=%s AND revision=%s RETURNING *",
                    (body.plan.folder, row["id"], row["revision"]),
                ).fetchone()
                if not changed:
                    raise HTTPException(409, "Ordner inzwischen geändert.")
                changed_dirs.append(files.public_file(changed))
                event(db, target, "folder.changed", {"id": str(row["id"])})
            for row in top_files:
                versions = db.execute(
                    """UPDATE files SET folder_id=%s,revision=revision+1,updated=now()
                    WHERE family=(SELECT family FROM files WHERE id=%s AND revision=%s AND current)
                    AND data_owner=%s RETURNING *""",
                    (body.plan.folder, row["id"], row["revision"], target),
                ).fetchall()
                changed = next((r for r in versions if r["id"] == row["id"]), None)
                if not changed:
                    raise HTTPException(409, "Datei inzwischen geändert.")
                changed_files.append(files.public_file(changed))
                event(db, target, "file.changed", {"id": str(row["id"]), "family": str(row["family"])})
            for upload in result["uploads"]:
                if upload["state"] != "not_started":
                    continue
                original = next(item for item in body.plan.uploads if item.request_id == upload["request_id"])
                next_body = original.body.model_dump(mode="json", exclude={"workspace", "workspace_id"})
                upload["id"] = drive_uploads.identity(user, target, original.request_id)
                if next_body["folder"] is None:
                    next_body["folder"] = str(body.plan.folder)
                replacement = next((r for r in changed_files if str(r["id"]) == next_body["replaces"]), None)
                if replacement:
                    next_body["revision"] = replacement["revision"]
                elif upload.get("replacement_revision"):
                    next_body["revision"] = upload["replacement_revision"]
                upload["next_body"] = next_body
                upload["approved_upload_fingerprint"] = hashlib.sha256(
                    json.dumps(
                        [
                            str(target),
                            next_body["name"],
                            str(next_body["folder"]),
                            str(next_body["replaces"]),
                            next_body["revision"],
                            next_body["sha256"],
                        ]
                    ).encode()
                ).hexdigest()
            result = jsonable_encoder(
                dict(
                    applied=True,
                    folder=result["folder"],
                    files=changed_files,
                    folders=changed_dirs,
                    uploads=result["uploads"],
                    fingerprint=body.fingerprint,
                )
            )
            db.execute(
                "INSERT INTO drive_binding_receipts(id,user_id,device_id,fingerprint,request,result) VALUES(%s,%s,%s,%s,%s,%s)",
                (
                    identity,
                    user["id"],
                    user["device_id"],
                    body.fingerprint,
                    Jsonb(body.plan.model_dump(mode="json")),
                    Jsonb(result),
                ),
            )
            return result
    except UniqueViolation:
        raise HTTPException(
            409, "Ein Zielname oder eine Kennung wurde inzwischen belegt. Erneut prüfen."
        ) from None
