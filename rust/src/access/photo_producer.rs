//! Global selection stays behind the access boundary; writers receive a rechecked manager actor.
use super::{Database, Device, Error, RequestTransaction, Session};
use crate::photo_catalog::mimes;
use sqlx::{Postgres, Row, Transaction};
use uuid::Uuid;

pub(crate) struct PhotoSchedule {
    _guard: Transaction<'static, Postgres>,
    pub(crate) candidates: Vec<(Uuid, Uuid, bool)>,
}

impl Database {
    pub async fn photo_producer_paused(&self) -> Result<Option<bool>, Error> {
        let mut tx = self.transaction().await?;
        let row: Option<String> = sqlx::query_scalar("SELECT name FROM service_health WHERE name IN ('photos-producer-enabled','photos-producer-paused') AND seen>now()-interval '45 seconds' ORDER BY seen DESC LIMIT 1")
            .fetch_optional(&mut *tx).await?;
        Ok(row.map(|name| name == "photos-producer-paused"))
    }

    pub(crate) async fn photo_schedule(
        &self,
        analysis_ready: bool,
    ) -> Result<Option<PhotoSchedule>, Error> {
        let mut tx = self.transaction().await?;
        let locked: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(86249053)")
            .fetch_one(&mut *tx)
            .await?;
        if !locked {
            return Ok(None);
        }
        let active:i64=sqlx::query_scalar("SELECT count(*) FROM tasks WHERE photo_background AND state NOT IN ('completed','failed','cancelled','interrupted')").fetch_one(&mut *tx).await?;
        if active >= 2 {
            return Ok(None);
        }
        let rows = sqlx::query(sqlx::AssertSqlSafe(crate::photo_producer::candidates_sql()))
            .bind(mimes())
            .bind(analysis_ready)
            .bind(2 - active)
            .fetch_all(&mut *tx)
            .await?;
        let candidates = rows
            .into_iter()
            .map(|r| {
                Ok((
                    r.try_get("id")?,
                    r.try_get("actor_id")?,
                    r.try_get::<&str, _>("kind")? == "photo_analyze",
                ))
            })
            .collect::<Result<Vec<_>, sqlx::Error>>()?;
        Ok(Some(PhotoSchedule {
            _guard: tx,
            candidates,
        }))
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
