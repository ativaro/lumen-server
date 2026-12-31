//! Privileged storage metadata stays behind the actor transaction boundary.
use axum::http::StatusCode;
use sqlx::Row;
use std::{
    os::fd::AsFd,
    sync::{
        Mutex, MutexGuard, PoisonError,
        atomic::{AtomicU64, Ordering},
    },
    time::{Duration, Instant},
};
use uuid::Uuid;

use super::{Database, RequestTransaction};
use crate::{api::ApiError, file_upload::Owner};

/// How many transfers may wait for one of the two that run (`waiting::WAIT` for a place or a lock).
// fixed, sized for 70 people on one server.
static UPLOAD_LINE: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(100);
const UPLOADS_BUSY: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Übertragungen sind ausgelastet. Bitte kurz warten und erneut versuchen.",
);

/// What arrivals have announced for a volume and not yet written there; `keep` is what their writer leaves free.
struct Share {
    id: u64,
    volume: u64,
    left: u64,
    keep: u64,
}
// one list for all volumes: the arrivals and the files still being saved, a few dozen at most. A slow
// sender keeps what it announced; only who does not fit beside it is told "busy".
static SHARES: Mutex<Vec<Share>> = Mutex::new(Vec::new());

fn shares() -> MutexGuard<'static, Vec<Share>> {
    SHARES.lock().unwrap_or_else(PoisonError::into_inner)
}

/// The volume `file` lies on, its size and what is free there.
fn volume(file: &impl AsFd) -> Result<(u64, u64, u64), ApiError> {
    let (total, free) = crate::file_copy::sizes(file)?;
    let id = rustix::fs::fstat(file)
        .map_err(|_| crate::file_copy::STORAGE)?
        .st_dev;
    Ok((id, total, free))
}

/// The share of one arrival, given back when dropped: keep it as long as its file.
pub struct Room {
    id: u64,
    full: &'static str,
}

impl Drop for Room {
    fn drop(&mut self) {
        shares().retain(|share| share.id != self.id);
    }
}

impl Room {
    async fn take(
        file: &impl AsFd,
        size: u64,
        keep: Option<u64>,
        full: &'static str,
        wait: Duration,
    ) -> Result<Self, ApiError> {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let until = Instant::now() + wait;
        loop {
            let (volume, total, free) = volume(file)?;
            let keep = keep.unwrap_or_else(|| crate::file_copy::kept_free(total));
            if size > total.saturating_sub(keep) {
                return Err(ApiError(StatusCode::INSUFFICIENT_STORAGE, full));
            }
            {
                let mut shares = shares();
                let (others, promised, kept) = shares
                    .iter()
                    .filter(|share| share.volume == volume)
                    .fold((false, 0u64, keep), |(_, sum, kept), share| {
                        (true, sum.saturating_add(share.left), kept.max(share.keep))
                    });
                // Alone, anyone starts: the check at each block says whether the volume is full.
                if !others
                    || size == 0
                    || promised.saturating_add(size) <= free.saturating_sub(kept)
                {
                    let id = NEXT.fetch_add(1, Ordering::Relaxed);
                    shares.push(Share {
                        id,
                        volume,
                        left: size,
                        keep,
                    });
                    return Ok(Self { id, full });
                }
            }
            if Instant::now() >= until {
                return Err(UPLOADS_BUSY);
            }
            // Room comes back with a closed file, not with a permit: look again. No line, a small one passes.
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
    }

    /// Before a block: the volume keeps its reserve, and what goes beyond the announced share takes nothing the
    /// others still have to write. Short of room beside others is "busy", alone "full".
    pub fn check(&self, file: &impl AsFd, bytes: u64) -> Result<(), ApiError> {
        let (volume, _, free) = volume(file)?;
        let shares = shares();
        let (mut own, mut keep, mut promised, mut others) = (0, 0, 0u64, false);
        for share in shares.iter().filter(|share| share.volume == volume) {
            promised = promised.saturating_add(share.left);
            if share.id == self.id {
                (own, keep) = (share.left, share.keep);
            } else {
                others = true;
            }
        }
        let spare = free.saturating_sub(keep);
        if bytes <= spare && (bytes <= own || bytes - own <= spare.saturating_sub(promised)) {
            Ok(())
        } else if others {
            Err(UPLOADS_BUSY)
        } else {
            Err(ApiError(StatusCode::INSUFFICIENT_STORAGE, self.full))
        }
    }

    /// After a block is written it shows in what is free, and is no longer to come.
    pub fn wrote(&self, bytes: u64) {
        if let Some(share) = shares().iter_mut().find(|share| share.id == self.id) {
            share.left = share.left.saturating_sub(bytes);
        }
    }
}

/// A place among the arrivals, and what its wait in line has left of the one wait for room.
pub struct Arriving {
    _place: tokio::sync::OwnedSemaphorePermit,
    wait: Duration,
}

impl Arriving {
    /// Room beside `file` for the `size` bytes its sender announced (0: it did not say). Several arrivals share a
    /// small `/tmp`: one that does not fit beside what the others still have to write waits for them.
    pub async fn room(&self, file: &(impl AsFd + Sync), size: u64) -> Result<Room, ApiError> {
        let full = "Der Verarbeitungs- oder Zielspeicher ist voll.";
        Room::take(file, size, None, full, self.wait).await
    }

    /// The same for a writer with a reserve and a sentence of its own.
    pub async fn room_keeping(
        &self,
        file: &(impl AsFd + Sync),
        size: u64,
        keep: u64,
        full: &'static str,
    ) -> Result<Room, ApiError> {
        Room::take(file, size, Some(keep), full, self.wait).await
    }
}

impl Database {
    pub(crate) async fn write_inbox_task(
        &self,
        target: &str,
        key: &str,
        source: std::fs::File,
    ) -> Result<(), ApiError> {
        crate::file_write::put(&self.storage_url, target, key, source, false).await
    }
    pub(crate) async fn write_inbox_attachment(
        &self,
        target: &str,
        id: Uuid,
        source: std::fs::File,
    ) -> Result<(), ApiError> {
        crate::file_write::put(
            &self.storage_url,
            target,
            &format!("inbox-attachment-{}", id.simple()),
            source,
            true,
        )
        .await
    }
    /// One of the two transfers that run at once; who finds both taken waits in line. Only for a caller that holds no
    /// transaction: whoever waits must not keep a connection of the pool.
    pub async fn upload_slot(&self) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        // Leave pool capacity for readers and each publisher's separate committed GC marker.
        crate::waiting::turn(&self.upload_slots, &UPLOAD_LINE, crate::waiting::WAIT)
            .await
            .ok_or(UPLOADS_BUSY)
    }
    /// Finishing a transfer reads and writes the whole file, for a large one over minutes: places of their own, so
    /// that no part and no other save waits behind it.
    // four, each holds a connection of the pool as long as its file takes.
    pub(crate) async fn finish_slot(&self) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        crate::waiting::turn(&self.finish_slots, &UPLOAD_LINE, crate::waiting::WAIT)
            .await
            .ok_or(UPLOADS_BUSY)
    }
    /// Beginning a transfer and keeping its parts. Adding a photo library does this for hours, three files at a time:
    /// with places of its own it leaves the two of `upload_slots` to every other save.
    pub(crate) async fn part_slot(&self) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        crate::waiting::turn(&self.part_slots, &UPLOAD_LINE, crate::waiting::WAIT)
            .await
            .ok_or(UPLOADS_BUSY)
    }
    /// Network reads have their own places. Hold one until a writer takes over, so even the
    /// requests in line are bounded. Parts use at most 4 MiB each, larger bodies stream to
    /// temporary files with a free-space reserve on their actual volume.
    pub async fn arriving_upload(&self) -> Result<Arriving, ApiError> {
        let since = Instant::now();
        let place =
            crate::waiting::turn(&self.arriving_uploads, &UPLOAD_LINE, crate::waiting::WAIT)
                .await
                .ok_or(UPLOADS_BUSY)?;
        Ok(Arriving {
            _place: place,
            wait: crate::waiting::WAIT.saturating_sub(since.elapsed()),
        })
    }
    /// For a caller inside a transaction, which is refused at once instead of waiting with it.
    pub(crate) fn upload_slot_now(&self) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        self.upload_slots
            .clone()
            .try_acquire_owned()
            .map_err(|_| UPLOADS_BUSY)
    }
    pub async fn register_upload(&self, target: &str, id: Uuid) -> Result<(), ApiError> {
        let mut tx = self.transaction().await?;
        let occupied: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM files WHERE id=$1)
             OR EXISTS(SELECT 1 FROM events WHERE subject=$1::uuid::text AND kind='file.purged')",
        )
        .bind(id)
        .fetch_one(&mut *tx)
        .await?;
        if occupied {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Dateikennung ist bereits belegt.",
            ));
        }
        sqlx::query("INSERT INTO storage_gc(target_id,key) VALUES($1,$2) ON CONFLICT DO NOTHING")
            .bind(target)
            .bind(id.to_string())
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        Ok(())
    }

    pub async fn write_upload(
        &self,
        target: &str,
        id: Uuid,
        source: std::fs::File,
    ) -> Result<(), ApiError> {
        crate::file_write::put(&self.storage_url, target, &id.to_string(), source, false).await
    }
}

impl RequestTransaction {
    pub async fn app_data_target(&mut self) -> Result<String, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let target: Option<String> =
            sqlx::query_scalar("SELECT target_id FROM storage_classes WHERE name='app_data'")
                .fetch_optional(self.connection())
                .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        target.ok_or(ApiError(
            StatusCode::CONFLICT,
            "Bitte zuerst Speicher einrichten: Anwendungsdaten.",
        ))
    }
    /// Verify the reservation of an already visible immutable receipt, never a caller locator.
    pub(crate) async fn copy_reservation(
        &mut self,
        identity: Uuid,
        size: i64,
        sha: &str,
    ) -> Result<bool, ApiError> {
        let row = sqlx::query(
            "SELECT storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE id=$1",
        )
        .bind(identity)
        .fetch_one(self.connection())
        .await?;
        let target: String = row.try_get("storage_target")?;
        let key: String = row.try_get("key")?;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let matches:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM storage_objects WHERE target_id=$1 AND key=$2 AND size=$3 AND sha256=$4)").bind(target).bind(key).bind(size).bind(sha).fetch_one(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(matches)
    }
    /// Called after the INSERT, so a concurrent deletion of this ID has committed.
    pub(crate) async fn retired_folder(&mut self, id: Uuid) -> Result<bool, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let retired = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM events WHERE subject=$1::uuid::text AND kind='folder.purged')"
        ).bind(id).fetch_one(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(retired)
    }

    /// Private ancestry validation after the caller has locked an authorized owner's mutation.
    pub(crate) async fn folder_tree(
        &mut self,
        owner: &Owner,
    ) -> Result<std::collections::HashMap<Uuid, (Option<Uuid>, bool)>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let rows=sqlx::query("SELECT id,parent_id,trashed FROM file_folders WHERE data_owner=$1::text::lumen_data_owner LIMIT 10001")
            .bind(owner.sql()).fetch_all(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if rows.len() > 10000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Maximal 10000 Drive-Ordner pro Bereich.",
            ));
        }
        rows.iter()
            .map(|r| {
                Ok((
                    r.try_get("id")?,
                    (r.try_get("parent_id")?, r.try_get("trashed")?),
                ))
            })
            .collect()
    }
    pub(crate) async fn cancel_transfer(&mut self, id: Uuid) -> Result<bool, ApiError> {
        if matches!(&self.session.device, super::Device::Desktop { app, .. } if app != "chat" && app != "photos")
        {
            return Err(super::Error::Scope.into());
        }
        let row = self.transfer(id).await?;
        if row.metadata.get("import_id").is_some()
            && sqlx::query_scalar::<_, bool>(
                "SELECT EXISTS(SELECT FROM photo_import_parts WHERE id=$1)",
            )
            .bind(id)
            .fetch_one(self.connection())
            .await?
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Teil gehört bereits zum Import.",
            ));
        }
        let completed = row.completed;
        let user = self.session.id;
        let principal = crate::drive_upload::principal(&self.session);
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
            .execute(self.connection())
            .await?;
        tokio::task::spawn_blocking(move || crate::drive_upload::discard(id))
            .await
            .map_err(|_| ApiError::from(super::Error::Database))??;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("DELETE FROM drive_uploads WHERE id=$1 AND user_id=$2 AND device_id=$3")
            .bind(id)
            .bind(user)
            .bind(principal)
            .execute(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(completed)
    }

    /// An advisory lock a transfer waits for (PostgreSQL grants it in the order asked), instead of failing at once or
    /// after the two seconds of an ordinary request.
    pub(crate) async fn transfer_turn(&mut self, key: &str) -> Result<(), ApiError> {
        sqlx::raw_sql(crate::waiting::wait_for_locks("SET LOCAL"))
            .execute(self.connection())
            .await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(self.connection())
            .await
            .map_err(|error| {
                let waited_out = error
                    .as_database_error()
                    .is_some_and(|e| e.code().as_deref() == Some("55P03"));
                if waited_out {
                    UPLOADS_BUSY
                } else {
                    error.into()
                }
            })?;
        // Back to the pool's own limits (`access::reset_sql`).
        sqlx::raw_sql("SET LOCAL statement_timeout='5s'; SET LOCAL lock_timeout='2s'")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub async fn upload_quota(
        &mut self,
        owner: &Owner,
        size: u64,
        limit: u64,
    ) -> Result<(), ApiError> {
        self.transfer_turn(&owner.key()).await?;
        // Publishers also rely on the owner lock when there is no quota to check.
        if limit == crate::file_upload::NO_QUOTA {
            return Ok(());
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let stored: i64 = sqlx::query_scalar("SELECT (coalesce(sum(size),0)+(SELECT coalesce(sum(size),0) FROM photo_import_items WHERE data_owner=$1::text::lumen_data_owner AND staged IS NOT NULL))::bigint FROM files WHERE data_owner=$1::text::lumen_data_owner")
            .bind(owner.sql()).fetch_one(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if (stored as u64).saturating_add(size) > limit {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Speicherlimit erreicht.",
            ));
        }
        Ok(())
    }

    pub async fn upload_target(&mut self, photos: bool) -> Result<String, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let target: Option<String> =
            sqlx::query_scalar("SELECT target_id FROM storage_classes WHERE name=$1")
                .bind(if photos { "photos" } else { "data" })
                .fetch_optional(self.connection())
                .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        target.ok_or(ApiError(
            StatusCode::CONFLICT,
            if photos {
                "Bitte zuerst Speicher einrichten: Photos."
            } else {
                "Bitte zuerst Speicher einrichten: Drive."
            },
        ))
    }

    pub async fn upload_publication_lock(
        &mut self,
        target: &str,
        id: Uuid,
    ) -> Result<(), ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let exists =
            sqlx::query("SELECT 1 FROM storage_gc WHERE target_id=$1 AND key=$2 FOR UPDATE")
                .bind(target)
                .bind(id.to_string())
                .fetch_optional(self.connection())
                .await?
                .is_some();
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if !exists {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Übertragung wurde bereinigt. Bitte erneut versuchen.",
            ));
        }
        // Writing and reading back a large file takes longer than any fixed time: the transaction waits for it. Where a
        // publication has a deadline, its own task holds it.
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub async fn complete_upload(&mut self, target: &str, id: Uuid) -> Result<(), ApiError> {
        // Resolve the result through RLS before retiring the committed recovery marker.
        let row = sqlx::query(
            "SELECT storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE id=$1",
        )
        .bind(id)
        .fetch_one(self.connection())
        .await?;
        if row.try_get::<String, _>("storage_target")? != target
            || row.try_get::<String, _>("key")? != id.to_string()
        {
            return Err(super::Error::Database.into());
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("DELETE FROM storage_gc WHERE target_id=$1 AND key=$2")
            .bind(target)
            .bind(id.to_string())
            .execute(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub(crate) async fn upload_folder_exists(
        &mut self,
        owner: &Owner,
        folder: Uuid,
        existing: bool,
    ) -> Result<bool, ApiError> {
        if existing {
            sqlx::query("RESET ROLE").execute(self.connection()).await?;
        }
        let found = sqlx::query("SELECT 1 FROM file_folders WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND NOT trashed")
            .bind(folder).bind(owner.sql()).fetch_optional(self.connection()).await?.is_some();
        if existing {
            sqlx::query("SET LOCAL ROLE lumen_app")
                .execute(self.connection())
                .await?;
        }
        Ok(found)
    }
}
