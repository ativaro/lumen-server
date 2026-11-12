"""Python Drive helpers kept for the historical binding/Mobile upload migrations and Inbox; Drive itself is native."""

import hashlib
import json
from uuid import UUID
from fastapi import APIRouter, HTTPException
from . import files
from .db import connection
from .drive_binding_migration import router as migration_router
from .mobile_upload_migration import review as review_mobile_upload,adopt as adopt_mobile_upload

router = APIRouter(prefix="/bridge/drive")
web_router = APIRouter(prefix="/api/drive")
router.include_router(migration_router)
web_router.add_api_route('/uploads/{request_id}/review',review_mobile_upload,methods=['POST'])
web_router.add_api_route('/uploads/{request_id}/adopt',adopt_mobile_upload,methods=['POST'])


def inventory(user, after=None, limit=200, *, browse=False, folder=None, search=""):
    hide_photos = user.get('device_kind') == 'mobile' and 'photos' not in user['capabilities']
    with connection(user["id"]) as db:
        stamp = account_stamp(db, user)
        cursor = db.execute(
            "SELECT coalesce(max(id),0) n FROM events"
        ).fetchone()["n"]
        rows = db.execute(
            """SELECT f.*, (coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) OR f.family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write,
            (f.data_owner).user_id<>lumen_uid() AS shared_with_me,
            EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=%s) AS favorite
            FROM files f WHERE purpose='user' AND current AND family>%s
            AND (NOT %s OR NOT trashed)
            AND (NOT %s OR %s<>'' OR folder_id IS NOT DISTINCT FROM %s::uuid)
            AND name ILIKE %s
            AND (NOT %s OR NOT lumen_photo_contains(f.data_owner,f.folder_id)) ORDER BY family LIMIT %s""",
            (user["id"], after or UUID(int=0), browse, browse, search, folder,
             "%"+search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")+"%", hide_photos, limit + 1),
        ).fetchall()
        folders = (
            db.execute(
                "SELECT f.*, (coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) OR f.id IN(SELECT id FROM lumen_drive_shared_folders(true))) AS can_write, (f.data_owner).user_id<>lumen_uid() AS shared_with_me FROM file_folders f WHERE (NOT %s OR NOT lumen_photo_contains(data_owner,id)) ORDER BY id LIMIT 100001", (hide_photos,)
            ).fetchall()
            if after is None
            else []
        )
    if len(folders) > 100000:
        raise HTTPException(413, "Drive-Bestand zu groß für diesen Abgleich.")
    return dict(
        items=[files.public_file(r) for r in rows[:limit]],
        folders=[files.public_file(r) for r in folders],
        next=str(rows[limit - 1]["family"]) if len(rows) > limit else None,
        cursor=f"3:{stamp}:{cursor}",
    )


def account_stamp(db, user):
    grants = db.execute("WITH destinations AS (SELECT lumen_data_destinations() AS id) SELECT id,lumen_data_role(id) AS role FROM destinations ORDER BY lumen_data_key(id)").fetchall()
    for grant in grants:
        db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(grant["id"]),))
    shares = db.execute("SELECT id FROM drive_shares WHERE recipient_id=lumen_uid() ORDER BY id").fetchall()
    families = db.execute("SELECT family FROM lumen_drive_shared_families() ORDER BY family").fetchall() if shares else []
    folders = db.execute("SELECT id FROM lumen_drive_shared_folders() ORDER BY id").fetchall() if shares else []
    # A move out of a shared subtree must invalidate cached desktop inventories too.
    return hashlib.sha256(json.dumps([str(user["id"]),
        [(str(g["id"]), g["role"]) for g in grants], sorted(user.get("capabilities", [])),
        [str(s["id"]) for s in shares], [str(f["family"]) for f in families], [str(f["id"]) for f in folders]]).encode()).hexdigest()
