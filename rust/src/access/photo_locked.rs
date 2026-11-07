//! Retire plaintext only after an authorized source and the actor's opaque envelope were locked.
use super::RequestTransaction;
use crate::{access::Error, api::ApiError, file_upload::Owner};
use sqlx::Row;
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
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let busy: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE media_file=$1 AND state NOT IN ('completed','failed','cancelled','interrupted'))")
            .bind(source).fetch_one(self.connection()).await?;
        if busy {
            sqlx::query("SET LOCAL ROLE lumen_app")
                .execute(self.connection())
                .await?;
            return Err(ApiError(
                axum::http::StatusCode::CONFLICT,
                "Für dieses Foto läuft noch ein Auftrag. Bitte zuerst abschließen oder stoppen.",
            ));
        }

        let old=sqlx::query("SELECT id,storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE data_owner=$1::text::lumen_data_owner AND (id=$2 OR (saved_from=$2 AND purpose='photo_preview') OR (purpose='task_result' AND EXISTS(SELECT 1 FROM tasks t WHERE t.artifact_id=files.id AND t.actor_id=files.author_id AND t.media_file=$2 AND t.kind IN ('photo_process','photo_analyze','photo_edit','photo_ocr')))) FOR UPDATE")
            .bind(owner.sql()).bind(source).fetch_all(self.connection()).await?;
        for (table, column) in [
            ("photos", "file_id"),
            ("photo_analysis", "file_id"),
            ("photo_faces", "file_id"),
            ("photo_labels", "family"),
            ("reader_marks", "file_id"),
            ("file_favorites", "family"),
            ("photo_album_items", "family"),
        ] {
            let id = if column == "family" { family } else { source };
            sqlx::query(sqlx::AssertSqlSafe(format!(
                "DELETE FROM {table} WHERE {column}=$1"
            )))
            .bind(id)
            .execute(self.connection())
            .await?;
        }
        sqlx::query("UPDATE tasks SET title='Geschütztes Foto',prompt='',result='',error='',photo_recipe=NULL,artifact_id=NULL,revision=revision+1 WHERE media_file=$1 AND kind IN ('photo_process','photo_analyze','photo_edit','photo_ocr')").bind(source).execute(self.connection()).await?;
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
}
