//! Retire plaintext only after an authorized source and the actor's opaque envelope were locked.
use super::RequestTransaction;
use crate::{access::Error, api::ApiError, file_upload::Owner};
use serde_json::Value;
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

impl RequestTransaction {
    pub(crate) async fn retire_photo_plaintext(
        &mut self,
        source: Uuid,
        encrypted: Uuid,
    ) -> Result<(), ApiError> {
        let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,family FROM files WHERE id=$1 AND purpose='user' AND current AND NOT trashed FOR UPDATE")
            .bind(source).fetch_one(self.connection()).await?;
        let owner = Owner::row(&row)?;
        let family: Uuid = row.try_get("family")?;
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(self.connection())
            .await
            .map_err(|_| Error::Scope)?;
        let actor = self.session.id;
        let sealed=sqlx::query("SELECT f.sha256,f.storage_target,f.storage_key FROM photo_locked_assets a JOIN files f ON f.id=a.id WHERE a.id=$1 AND a.user_id=$2 AND NOT a.trashed AND f.purpose='photo_locked'")
            .bind(encrypted).bind(actor).fetch_one(self.connection()).await?;
        let checksum: String = sealed.try_get("sha256")?;
        let target: String = sealed.try_get("storage_target")?;
        let key: String = sealed.try_get("storage_key")?;
        let derived = self.photo_dependents(&owner, &[source]).await?;
        let mut ids = vec![source];
        ids.extend(derived.iter().filter(|row| row.3).map(|row| row.0));
        let old = sqlx::query("SELECT id,storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE id=ANY($1)")
            .bind(&ids).fetch_all(self.connection()).await?;
        self.retire_photo_data(&owner, &[source], &[family], true)
            .await?;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        for file in old {
            let id: Uuid = file.try_get("id")?;
            let previous: String = file.try_get("storage_target")?;
            let previous_key: String = file.try_get("key")?;
            sqlx::query("UPDATE files SET name=id::text||'.lumen-photo',mime='application/octet-stream',purpose='photo_locked',trashed=true,folder_id=NULL,sha256=$1,size=0,storage_target=$2,storage_key=$3,upload_fingerprint=NULL,revision=revision+1,updated=now() WHERE id=$4")
                .bind(&checksum).bind(&target).bind(&key).bind(id).execute(self.connection()).await?;
            sqlx::query("INSERT INTO storage_gc(target_id,key) SELECT $1,$2 WHERE NOT EXISTS(SELECT 1 FROM files WHERE storage_target=$1 AND coalesce(storage_key,id::text)=$2) ON CONFLICT DO NOTHING")
                .bind(previous).bind(previous_key).execute(self.connection()).await?;
        }
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        crate::drive_edit::event(
            self,
            &owner,
            "file.removed",
            serde_json::json!({"id":source,"family":family}),
        )
        .await?;
        Ok(())
    }

    /// An FK cascade could erase private annotations invisible to the owner. Inspect only
    /// IDs already locked by this actor (including derivatives), never return a foreign name.
    pub(crate) async fn trash_blocker(
        &mut self,
        ids: &[Uuid],
    ) -> Result<Option<(Uuid, &'static str, &'static str)>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let blocked: Option<(Uuid,i32)> = sqlx::query_as(
            "SELECT file_id,1 FROM reader_marks WHERE file_id=ANY($1)
             UNION ALL SELECT media_file,2 FROM tasks WHERE media_file=ANY($1) AND NOT photo_background
               AND state NOT IN ('completed','failed','cancelled','interrupted')
             UNION ALL SELECT i.file_id,2 FROM photo_import_items i JOIN tasks t ON t.photo_import_id=i.import_id
               WHERE i.file_id=ANY($1) AND t.state NOT IN ('completed','failed','cancelled','interrupted')
             UNION ALL SELECT file_id,3 FROM desktop_actions WHERE file_id=ANY($1)
             UNION ALL SELECT artifact_id,3 FROM handoffs WHERE artifact_id=ANY($1)
             UNION ALL SELECT payload_id,3 FROM audio_records WHERE payload_id=ANY($1)
             UNION ALL SELECT input_id,3 FROM compose_pdf_jobs WHERE input_id=ANY($1)
             UNION ALL SELECT output_id,3 FROM compose_pdf_jobs WHERE output_id=ANY($1)
             UNION ALL SELECT id,3 FROM photo_locked_assets WHERE id=ANY($1)
             UNION ALL SELECT thumbnail_id,3 FROM photos WHERE thumbnail_id=ANY($1) AND NOT file_id=ANY($1)
             UNION ALL SELECT preview_id,3 FROM photos WHERE preview_id=ANY($1) AND NOT file_id=ANY($1)
             LIMIT 1"
        ).persistent(false) // A plan kept for any number of files walks them all for each photo.
        .bind(ids).fetch_optional(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        // The refusal of the whole action, and the line of a project's trash that stays behind.
        Ok(blocked.map(|(id, reason)| match reason {
            1 => (
                id,
                "„{0}“ hat noch Lesemarkierungen, deshalb wurde nichts gelöscht.",
                "Projekt „{1}“: „{0}“ hat noch Lesemarkierungen. Sein Papierkorb bleibt.",
            ),
            2 => (
                id,
                "Für „{0}“ läuft noch ein Auftrag, deshalb wurde nichts gelöscht.",
                "Projekt „{1}“: Für „{0}“ läuft noch ein Auftrag. Sein Papierkorb bleibt.",
            ),
            _ => (
                id,
                "„{0}“ wird noch verwendet, deshalb wurde nichts gelöscht.",
                "Projekt „{1}“: „{0}“ wird noch verwendet. Sein Papierkorb bleibt.",
            ),
        }))
    }

    /// The shares of entries already locked by this actor, to count, sign and drop: her own. In a project's trash
    /// also the direct ones another member made, which row policies hide from her.
    pub(crate) async fn trash_shares(
        &mut self,
        project: bool,
        families: &[Uuid],
        folders: &[Uuid],
        parents: &[Uuid],
    ) -> Result<Vec<(bool, SqlJson<Value>)>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let rows = sqlx::query_as(
            "WITH RECURSIVE ancestors(id) AS (
               SELECT unnest($3::uuid[]) UNION SELECT parent_id FROM file_folders f JOIN ancestors a ON a.id=f.id
               WHERE f.parent_id IS NOT NULL
             )
             SELECT (resource_kind='file' OR resource_id=ANY($2)),to_jsonb(s)
             FROM drive_shares s WHERE
             ((resource_kind='file' AND resource_id=ANY($1)) OR
              (resource_kind='folder' AND resource_id IN (SELECT id FROM ancestors)))
             AND (owner_id=lumen_uid() OR $4 AND (resource_kind='file' OR resource_id=ANY($2)))
             ORDER BY s.id FOR UPDATE",
        )
        .bind(families)
        .bind(folders)
        .bind(parents)
        .bind(project)
        .fetch_all(self.connection())
        .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(rows)
    }

    /// Exactly the shares `trash_shares` counted as direct.
    pub(crate) async fn drop_trash_shares(
        &mut self,
        project: bool,
        families: &[Uuid],
        folders: &[Uuid],
    ) -> Result<(), ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query(
            "DELETE FROM drive_shares WHERE (owner_id=lumen_uid() OR $3) AND
             ((resource_kind='file' AND resource_id=ANY($1)) OR (resource_kind='folder' AND resource_id=ANY($2)))",
        )
        .bind(families)
        .bind(folders)
        .bind(project)
        .execute(self.connection())
        .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    /// Only the caller's locked sources can supply a derivative. Include surviving copies
    /// in the confirmation snapshot, never in the removal set. No ID from metadata is trusted.
    pub(crate) async fn photo_dependents(
        &mut self,
        owner: &Owner,
        versions: &[Uuid],
    ) -> Result<Vec<(Uuid, Uuid, i64, bool)>, ApiError> {
        Ok(sqlx::query_as(
            "WITH links AS (
                SELECT id, saved_from AS source, purpose='photo_preview' AS retire FROM files
                WHERE saved_from=ANY($1) AND data_owner=$2::text::lumen_data_owner
                UNION ALL
                SELECT f.id,t.media_file,true FROM tasks t JOIN files f ON f.id=t.artifact_id
                WHERE t.media_file=ANY($1) AND t.data_owner=$2::text::lumen_data_owner
                AND t.kind IN ('photo_process','photo_analyze','photo_edit','photo_ocr')
                AND f.data_owner=t.data_owner AND f.author_id=t.actor_id AND f.purpose='task_result'
             )
             SELECT f.id,l.source,f.revision::bigint,l.retire FROM links l JOIN files f ON f.id=l.id
             ORDER BY f.id,l.source FOR UPDATE OF f",
        )
        .bind(versions)
        .bind(owner.sql())
        .fetch_all(self.connection())
        .await?)
    }

    /// The source rows have been locked under the person's own role. Only their dependent
    /// records may be cleaned up here, including album entries hidden by row policies.
    pub(crate) async fn retire_photo_data(
        &mut self,
        owner: &Owner,
        versions: &[Uuid],
        families: &[Uuid],
        sealing: bool,
    ) -> Result<(), ApiError> {
        use crate::drive_edit::trash::FILE_BATCH;
        let title = if sealing {
            "Geschütztes Foto".to_owned()
        } else {
            crate::english::say(crate::english::chosen(self).await?, "Foto gelöscht")
        };
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        if sealing {
            let busy: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE media_file=ANY($1) AND state NOT IN ('completed','failed','cancelled','interrupted'))")
                .bind(versions).fetch_one(self.connection()).await?;
            if busy {
                return Err(ApiError(
                    axum::http::StatusCode::CONFLICT,
                    "Für dieses Foto läuft noch ein Auftrag. Bitte zuerst abschließen oder stoppen.",
                ));
            }
            sqlx::query("DELETE FROM reader_marks WHERE file_id=ANY($1)")
                .bind(versions)
                .execute(self.connection())
                .await?;
        }
        for chunk in families.chunks(FILE_BATCH) {
            sqlx::query(
                "DELETE FROM file_favorites WHERE family=ANY($1) AND ($2 OR user_id=lumen_uid())",
            )
            .bind(chunk)
            // Nobody's mark stays on a project file that is gone.
            .bind(sealing || owner.1.is_some())
            .execute(self.connection())
            .await?;
        }
        for chunk in families.chunks(FILE_BATCH) {
            sqlx::query("DELETE FROM photo_labels WHERE family=ANY($1)")
                .bind(chunk)
                .execute(self.connection())
                .await?;
            sqlx::query("DELETE FROM photo_album_items WHERE family=ANY($1)")
                .bind(chunk)
                .execute(self.connection())
                .await?;
        }
        // Every folder of her library, one in the trash included: what lay elsewhere in Drive was never a photo here.
        let library = crate::drive_edit::trash::protected_folders(self, owner).await?;
        for versions in versions.chunks(FILE_BATCH) {
            // Locking is no deletion: the hash of what is sealed is written nowhere.
            if owner.1.is_none() && !sealing {
                sqlx::query("INSERT INTO photo_import_exclusions(owner_user_id,sha256,size) SELECT owner_user_id,sha256,size FROM files WHERE id=ANY($1) AND purpose='user' AND mime=ANY($2) AND sha256 IS NOT NULL AND folder_id=ANY($3) ON CONFLICT DO NOTHING")
                    .bind(versions).bind(crate::photo_catalog::mimes()).bind(&library).execute(self.connection()).await?;
            }
            sqlx::query("UPDATE photo_import_items SET file_id=NULL,role=NULL,mime=CASE WHEN role='media' THEN mime ELSE '' END,path='—',sha256=NULL,stamp='{}',facts=NULL,offered=NULL,notice='',state='skipped',error=$2 WHERE part IS NOT NULL AND file_id=ANY($1)").bind(versions).bind(if sealing { "In den gesperrten Ordner gelegt." } else { "Foto gelöscht" }).execute(self.connection()).await?;
            for sql in [
                "DELETE FROM photos WHERE file_id=ANY($1)",
                "DELETE FROM photo_analysis WHERE file_id=ANY($1)",
                "DELETE FROM photo_import_items WHERE file_id=ANY($1)",
            ] {
                sqlx::query(sqlx::AssertSqlSafe(sql))
                    .bind(versions)
                    .execute(self.connection())
                    .await?;
            }
            let people: Vec<Uuid> = sqlx::query_scalar(
                "DELETE FROM photo_faces WHERE file_id=ANY($1) RETURNING person_id",
            )
            .bind(versions)
            .fetch_all(self.connection())
            .await?;
            if !people.is_empty() {
                sqlx::query("DELETE FROM photo_people p WHERE p.id=ANY($1) AND p.data_owner=$2::text::lumen_data_owner
                AND NOT EXISTS(SELECT 1 FROM photo_faces f WHERE f.data_owner=p.data_owner AND f.person_id=p.id)")
                .bind(&people).bind(owner.sql()).execute(self.connection()).await?;
            }
            // Only a device-bound job needs its original inputs for the proof in 195.
            // Sealing still conceals the original name and recipe.
            sqlx::query(
                "UPDATE tasks SET title=$4,
            prompt=CASE WHEN $2 OR tool_device_id IS NULL THEN '' ELSE prompt END,
            photo_recipe=CASE WHEN $2 OR tool_device_id IS NULL THEN NULL ELSE photo_recipe END,
            result='',error='',artifact_id=NULL,revision=revision+1
            WHERE media_file=ANY($1) AND data_owner=$3::text::lumen_data_owner
            AND kind IN ('photo_process','photo_analyze','photo_edit','photo_ocr')",
            )
            .bind(versions)
            .bind(sealing)
            .bind(owner.sql())
            .bind(&title)
            .execute(self.connection())
            .await?;
        }
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }
}
