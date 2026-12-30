//! Global selection stays behind the access boundary; writers receive a rechecked manager actor.
use super::{Database, Device, Error, RequestTransaction, Session};
use crate::{photo_catalog::mimes, photo_producer::Photos};
use sqlx::{Postgres, Transaction};
use std::time::Duration;
use uuid::Uuid;

/// Only one worker chooses at a time, for as long as it holds this.
pub(crate) struct PhotoSchedule {
    guard: Transaction<'static, Postgres>,
    /// Who has an automatic photo job that is not finished: a further one only as `running` allows.
    pub(crate) busy: Vec<Uuid>,
    /// How many of those jobs are not paused: only they take a place or hold up the pass over old photos.
    pub(crate) working: usize,
    /// Only a running job may share its lane, and only for the same kind of work.
    pub(crate) running: Vec<(Uuid, bool)>,
}

impl PhotoSchedule {
    /// What is open in all libraries, oldest first per person: previews and, for whoever has none open, analyses.
    pub(crate) async fn look(
        &mut self,
        analysis_ready: bool,
    ) -> Result<Vec<(Uuid, Photos)>, Error> {
        // It rests in proportion to what it takes (`Pace`). With the usual five seconds a library that needs longer
        // would never get any further.
        sqlx::query("SET LOCAL statement_timeout='60s'")
            .execute(&mut *self.guard)
            .await?;
        let mut people: Vec<(Uuid, Photos)> = Vec::new();
        for analysis in [false, true] {
            if analysis && !analysis_ready {
                break;
            }
            let known: Vec<Uuid> = people.iter().map(|(actor, _)| *actor).collect();
            // Planned with the values each time: only so does Postgres know which of the two kinds is meant.
            let rows: Vec<(Uuid, Uuid)> =
                sqlx::query_as(sqlx::AssertSqlSafe(crate::photo_producer::candidates_sql()))
                    .persistent(false)
                    .bind(mimes())
                    .bind(known)
                    .bind(analysis)
                    .fetch_all(&mut *self.guard)
                    .await?;
            for (actor, file) in rows {
                match people.iter_mut().find(|(known, _)| *known == actor) {
                    Some((_, photos)) => photos.push_back((file, analysis)),
                    None => people.push((actor, [(file, analysis)].into())),
                }
            }
        }
        Ok(people)
    }
}

impl Database {
    pub async fn photo_producer_paused(&self) -> Result<Option<bool>, Error> {
        let mut tx = self.transaction().await?;
        let row: Option<String> = sqlx::query_scalar("SELECT name FROM service_health WHERE name IN ('photos-producer-enabled','photos-producer-paused') AND seen>now()-interval '45 seconds' ORDER BY seen DESC LIMIT 1")
            .fetch_optional(&mut *tx).await?;
        Ok(row.map(|name| name == "photos-producer-paused"))
    }

    /// Whether a file was added in this time: two seconds more, for one whose upload ended while the last look ran.
    pub(crate) async fn file_added(&self, within: Duration) -> Result<bool, Error> {
        let mut tx = self.transaction().await?;
        let added = sqlx::query_scalar("SELECT EXISTS(SELECT FROM files WHERE current AND purpose='user' AND created>now()-make_interval(secs=>$1))")
            .bind(within.as_secs_f64() + 2.0).fetch_one(&mut *tx).await?;
        tx.commit().await?;
        Ok(added)
    }

    pub(crate) async fn photo_schedule(&self) -> Result<Option<PhotoSchedule>, Error> {
        let mut tx = self.transaction().await?;
        let locked: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(86249053)")
            .fetch_one(&mut *tx)
            .await?;
        if !locked {
            return Ok(None);
        }
        // Held also while the pass over old photos copies and reads a file, which takes longer than the usual 15 s.
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
            .execute(&mut *tx)
            .await?;
        let jobs: Vec<(Uuid,bool,bool,bool)> = sqlx::query_as("SELECT actor_id,kind='photo_analyze',state='running',state<>'paused' FROM tasks WHERE photo_background AND state NOT IN ('completed','failed','cancelled','interrupted')")
            .fetch_all(&mut *tx).await?;
        let busy = jobs.iter().map(|j| j.0).collect();
        let working = jobs.iter().filter(|j| j.3).count();
        let running = jobs
            .iter()
            .filter(|j| j.2 && !jobs.iter().any(|other| other.0 == j.0 && !other.2))
            .map(|j| (j.0, j.1))
            .collect();
        Ok(Some(PhotoSchedule {
            guard: tx,
            busy,
            working,
            running,
        }))
    }

    /// With other work in progress, a photo started by hand included, only the oldest running photo job walks on. No
    /// lane less would help such a photo: it waits in the other queue.
    pub(crate) async fn photo_lanes(
        &self,
        walking: Option<Uuid>,
        began: std::time::Instant,
    ) -> Result<usize, Error> {
        let mut tx = self.transaction().await?;
        let (busy, first): (bool, bool) = sqlx::query_as(
            "SELECT
              EXISTS(SELECT FROM tasks WHERE NOT photo_background AND
                (state IN ('running','pause_requested') OR (state='queued' AND (asked OR manual_run
                  OR kind IN ('photo_process','photo_analyze','photo_edit','photo_ocr','photo_import'))))),
              $1::uuid IS NULL OR $1 IS NOT DISTINCT FROM
                (SELECT id FROM tasks WHERE photo_background AND state='running' ORDER BY created,id LIMIT 1)",
        )
        .bind(walking)
        .fetch_one(&mut *tx)
        .await?;
        tx.commit().await?;
        Ok(if busy || began.elapsed() >= crate::photo_producer::SLOW {
            usize::from(first)
        } else {
            crate::worker::jobs::photo_places()
        })
    }

    pub(crate) async fn begin_photo_background(
        &self,
        file: Uuid,
        actor: Uuid,
    ) -> Result<RequestTransaction, Error> {
        let mut tx = self.transaction().await?;
        let allowed:Option<Uuid>=sqlx::query_scalar("SELECT u.id FROM users u JOIN files f ON f.id=$1 WHERE u.id=$2 AND u.active AND lumen_data_actor_role(f.data_owner,u.id)='manager' FOR SHARE OF u")
            .bind(file).bind(actor).fetch_optional(&mut *tx).await?;
        if allowed.is_none() {
            return Err(Error::Scope);
        }
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(actor.to_string())
            .execute(&mut *tx)
            .await?;
        Ok(RequestTransaction {
            session: Session {
                id: actor,
                name: String::new(),
                email: String::new(),
                admin: false,
                csrf: String::new(),
                device: Device::Worker,
                capabilities: vec![],
            },
            transaction: tx,
            automation_origin: vec![],
            tool_scope: None,
            closed: Default::default(),
            _held: Default::default(),
        })
    }
}

impl PhotoSchedule {
    /// Merge two ordered index walks. Keep the walks and the lookup separate (OFFSET 0):
    /// driving from files would revisit the entire processed prefix for each success.
    /// Advance past offline objects until the next pass; `failed` are left out. Never enqueue an extra job.
    pub(crate) async fn capture(
        &mut self,
        after: Uuid,
        failed: &[Uuid],
    ) -> Result<Option<(Uuid, Uuid)>, Error> {
        let sql = format!(
            "WITH folders AS MATERIALIZED ({folders}), pending AS (
              (SELECT f.id FROM files f WHERE f.current AND f.purpose='user' AND f.mime LIKE 'video/%'
                AND f.id>$1 AND NOT EXISTS (SELECT FROM photos p WHERE p.file_id=f.id) ORDER BY f.id OFFSET 0)
              UNION ALL
              (SELECT file_id FROM photos WHERE processor_version<2 AND file_id>$1 ORDER BY file_id OFFSET 0)
              ORDER BY 1 OFFSET 0
            )
            SELECT f.id,manager.id FROM pending j CROSS JOIN LATERAL (SELECT * FROM files WHERE id=j.id OFFSET 0) f
            JOIN photo_libraries l ON l.data_owner=f.data_owner AND l.enabled
            CROSS JOIN LATERAL (
              SELECT u.id FROM users u WHERE u.active AND (l.owner_project_id IS NOT NULL OR u.id=l.owner_user_id)
              AND lumen_data_actor_role(l.data_owner,u.id)='manager'
              ORDER BY (u.id=l.owner_user_id) DESC,u.id LIMIT 1
            ) manager
            WHERE j.id<>ALL($3) AND f.current AND f.purpose='user' AND f.mime=ANY($2)
              AND f.folder_id IN (SELECT id FROM folders)
              AND NOT EXISTS (SELECT FROM photo_variants v JOIN photos p ON p.file_id=v.source_id
                  JOIN files original ON original.id=p.file_id AND original.current
                  WHERE v.file_id=f.id AND p.processor_version<2 AND original.folder_id IN (SELECT id FROM folders))
            ORDER BY j.id LIMIT 1",folders=include_str!("photo_folders.sql"));
        Ok(sqlx::query_as(sqlx::AssertSqlSafe(sql))
            .persistent(false)
            .bind(after)
            .bind(mimes())
            .bind(failed)
            .fetch_optional(&mut *self.guard)
            .await?)
    }
}
