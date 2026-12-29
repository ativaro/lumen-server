//! Global selection stays behind the access boundary; writers receive a rechecked manager actor.
use super::{Database, Device, Error, RequestTransaction, Session};
use crate::{photo_catalog::mimes, photo_producer::Photos};
use sqlx::{Postgres, Transaction};
use std::time::Duration;
use uuid::Uuid;

/// Only one worker chooses at a time, for as long as it holds this.
pub(crate) struct PhotoSchedule {
    guard: Transaction<'static, Postgres>,
    /// Who has an automatic photo job that is not finished.
    pub(crate) busy: Vec<Uuid>,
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
        let busy = sqlx::query_scalar("SELECT actor_id FROM tasks WHERE photo_background AND state NOT IN ('completed','failed','cancelled','interrupted')")
            .fetch_all(&mut *tx).await?;
        Ok(Some(PhotoSchedule { guard: tx, busy }))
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
