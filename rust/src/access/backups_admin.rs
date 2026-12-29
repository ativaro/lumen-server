//! Owner-filtered backup administration. Device backup tables have no RLS grant, so every
//! statement here binds the authenticated owner or device; repository bytes never enter it.
use axum::http::{HeaderMap, StatusCode};
use serde_json::Value;
use sqlx::{PgConnection, Postgres, Row, Transaction, types::Json};
use uuid::Uuid;

use super::{Database, Device, Error, RequestTransaction, Session, digest, single_header};
use crate::api::ApiError;

const ENDED: ApiError = ApiError(StatusCode::CONFLICT, "Sicherungszugriff beendet.");
const GRANT: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Wiederherstellungsfreigabe nicht verfügbar.",
);
const STALE: ApiError = ApiError(StatusCode::CONFLICT, "Veraltete Statusmeldung.");

pub(crate) struct Snapshot {
    pub id: String,
    pub captured_at: String,
    pub logical_bytes: Option<i64>,
    pub files: Option<i64>,
}

pub(crate) struct Report {
    pub run: Uuid,
    pub operation: String,
    pub state: String,
    pub error: String,
    pub full_check: bool,
    pub verify: bool,
}

pub(crate) struct CatalogueFilter {
    pub device: Option<Uuid>,
    pub query: String,
    pub after: Option<String>,
    pub before: Option<String>,
    pub pinned: bool,
    pub checked: Option<bool>,
    pub offset: i64,
    pub limit: i64,
    pub oldest: bool,
}

/// A storage target as the existing Python catalogue stores it; config stays encrypted.
pub(crate) struct Target {
    pub id: String,
    pub kind: String,
    pub checked: bool,
    pub config: Option<String>,
}

impl RequestTransaction {
    async fn owner(&mut self) -> Result<&mut PgConnection, Error> {
        sqlx::query("RESET ROLE")
            .execute(&mut *self.transaction)
            .await?;
        Ok(&mut self.transaction)
    }

    async fn restore_role(&mut self) -> Result<(), Error> {
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *self.transaction)
            .await?;
        Ok(())
    }

    fn device_id(&self) -> Result<Uuid, Error> {
        match self.session.device {
            Device::Paired(id) => Ok(id),
            _ => Err(Error::InvalidDeviceToken),
        }
    }

    pub(crate) async fn backup_devices(&mut self) -> Result<Value, ApiError> {
        let user = self.session.id;
        let rows: Json<Value> = sqlx::query_scalar("SELECT coalesce(json_agg(q ORDER BY q.name,q.id),'[]') FROM (SELECT id,name,kind,revoked,backup_disposition,last_backup,last_check,last_restore,backup_operation,backup_error,NOT revoked AND 'backup'=ANY(capabilities) AS can_restore,CASE WHEN backup_state='running' AND backup_seen<now()-interval '15 minutes' THEN 'interrupted' ELSE backup_state END AS backup_state FROM devices WHERE user_id=$1 AND kind!='mobile') q")
            .bind(user).fetch_one(self.owner().await?).await?;
        self.restore_role().await?;
        Ok(rows.0)
    }

    pub(crate) async fn backup_catalogue(
        &mut self,
        filter: &CatalogueFilter,
    ) -> Result<Value, ApiError> {
        let user = self.session.id;
        let condition = "d.user_id=$1 AND d.backup_disposition!='delete' AND ($2::uuid IS NULL OR s.device_id=$2) AND ($3::timestamptz IS NULL OR s.captured_at>=$3::timestamptz) AND ($4::timestamptz IS NULL OR s.captured_at<$4::timestamptz) AND (NOT $5 OR s.pinned) AND ($6::boolean IS NULL OR (s.checked_at IS NOT NULL)=$6) AND ($7='' OR position(lower($7) in lower(d.name||' '||s.label||' '||s.snapshot_id||' '||s.captured_at::text))>0)";
        let order = if filter.oldest { "ASC" } else { "DESC" };
        let sql = format!(
            "SELECT (SELECT count(*) FROM backup_snapshots s JOIN devices d ON d.id=s.device_id WHERE {condition}) AS total, (SELECT coalesce(json_agg(q),'[]') FROM (SELECT s.*,d.name AS device_name,d.revoked,r.name AS reporter_name FROM backup_snapshots s JOIN devices d ON d.id=s.device_id LEFT JOIN devices r ON r.id=s.reported_by AND r.user_id=d.user_id WHERE {condition} ORDER BY s.captured_at {order},s.device_id,s.snapshot_id LIMIT $8 OFFSET $9) q) AS items"
        );
        // Only the fixed ORDER keyword varies; all values are bound.
        let row = sqlx::query(sqlx::AssertSqlSafe(sql))
            .bind(user)
            .bind(filter.device)
            .bind(filter.after.as_deref())
            .bind(filter.before.as_deref())
            .bind(filter.pinned)
            .bind(filter.checked)
            .bind(&filter.query)
            .bind(filter.limit)
            .bind(filter.offset)
            .fetch_one(self.owner().await?)
            .await?;
        let value = serde_json::json!({
            "items": row.try_get::<Json<Value>, _>("items")?.0,
            "total": row.try_get::<i64, _>("total")?,
            "offset": filter.offset,
            "limit": filter.limit,
            "source": "device-reported",
        });
        self.restore_role().await?;
        Ok(value)
    }

    pub(crate) async fn backup_mark(
        &mut self,
        device: Uuid,
        snapshot: &str,
        pinned: bool,
        label: &str,
    ) -> Result<Option<Value>, ApiError> {
        let user = self.session.id;
        let row: Option<Json<Value>> = sqlx::query_scalar("WITH changed AS (UPDATE backup_snapshots s SET pinned=$1,label=$2 FROM devices d WHERE s.device_id=$3 AND s.snapshot_id=$4 AND d.id=s.device_id AND d.user_id=$5 AND d.backup_disposition!='delete' RETURNING s.*) SELECT row_to_json(changed) FROM changed")
            .bind(pinned).bind(label).bind(device).bind(snapshot).bind(user)
            .fetch_optional(self.owner().await?).await?;
        self.restore_role().await?;
        Ok(row.map(|v| v.0))
    }

    pub(crate) async fn backup_overview(&mut self) -> Result<Value, ApiError> {
        let user = self.session.id;
        let row = sqlx::query("SELECT (SELECT coalesce(json_agg(q),'[]') FROM (SELECT d.id,d.name,d.kind,d.revoked,d.backup_target,d.backup_disposition,d.last_backup,d.last_check,d.last_restore,(SELECT count(*) FROM backup_snapshots s WHERE s.device_id=d.id) AS snapshot_count,(SELECT min(captured_at) FROM backup_snapshots s WHERE s.device_id=d.id) AS oldest,(SELECT max(captured_at) FROM backup_snapshots s WHERE s.device_id=d.id) AS newest,CASE WHEN t.kind!='rest' THEN (SELECT coalesce(sum(size),0) FROM storage_backup_objects b WHERE b.device_id=d.id) ELSE NULL END AS stored_bytes FROM devices d JOIN storage_targets t ON t.id=d.backup_target WHERE d.user_id=$1 ORDER BY d.created,d.id) q) AS devices, (SELECT coalesce(json_agg(q),'[]') FROM (SELECT to_char(s.captured_at AT TIME ZONE 'UTC','YYYY-MM') AS month,count(*) AS count FROM backup_snapshots s JOIN devices d ON d.id=s.device_id WHERE d.user_id=$1 AND d.backup_disposition!='delete' GROUP BY 1 ORDER BY 1 DESC) q) AS months, (SELECT coalesce(json_agg(q),'[]') FROM (SELECT a.*,d.name AS device_name,t.name AS target_name,(a.state='running' AND a.updated<now()-interval '15 minutes') AS reporting_stale FROM backup_activity a JOIN devices d ON d.id=a.device_id LEFT JOIN devices t ON t.id=a.target_device AND t.user_id=d.user_id WHERE d.user_id=$1 ORDER BY a.started DESC,a.run LIMIT 100) q) AS history")
            .bind(user).fetch_one(self.owner().await?).await?;
        let value = serde_json::json!({
            "devices": row.try_get::<Json<Value>, _>("devices")?.0,
            "months": row.try_get::<Json<Value>, _>("months")?.0,
            "history": row.try_get::<Json<Value>, _>("history")?.0,
        });
        self.restore_role().await?;
        Ok(value)
    }

    /// The owner's device, its pinned target kind and, for object targets, the stored bytes.
    pub(crate) async fn device_backup_usage(
        &mut self,
        device: Uuid,
    ) -> Result<Option<(String, i64)>, ApiError> {
        let user = self.session.id;
        let row = sqlx::query("SELECT t.kind,(SELECT coalesce(sum(size),0)::bigint FROM storage_backup_objects WHERE device_id=d.id) AS size FROM devices d JOIN storage_targets t ON t.id=d.backup_target WHERE d.id=$1 AND d.user_id=$2")
            .bind(device).bind(user).fetch_optional(self.owner().await?).await?;
        self.restore_role().await?;
        Ok(match row {
            Some(row) => Some((row.try_get("kind")?, row.try_get("size")?)),
            None => None,
        })
    }

    pub(crate) async fn backup_retention(
        &mut self,
        device: Uuid,
        days: i32,
        weeks: i32,
        months: i32,
    ) -> Result<Option<Value>, ApiError> {
        let user = self.session.id;
        let db = self.owner().await?;
        let owned: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM devices WHERE id=$1 AND user_id=$2 AND backup_disposition!='delete')")
            .bind(device).bind(user).fetch_one(&mut *db).await?;
        if !owned {
            self.restore_role().await?;
            return Ok(None);
        }
        let row: Json<Value> = sqlx::query_scalar("WITH ranked AS (SELECT s.*, row_number() OVER(ORDER BY captured_at DESC,snapshot_id) AS newest, row_number() OVER(PARTITION BY date_trunc('day',captured_at AT TIME ZONE 'UTC') ORDER BY captured_at DESC,snapshot_id) AS day_rank, row_number() OVER(PARTITION BY date_trunc('week',captured_at AT TIME ZONE 'UTC') ORDER BY captured_at DESC,snapshot_id) AS week_rank, row_number() OVER(PARTITION BY date_trunc('month',captured_at AT TIME ZONE 'UTC') ORDER BY captured_at DESC,snapshot_id) AS month_rank FROM backup_snapshots s WHERE device_id=$1), planned AS (SELECT *, (pinned OR newest=1 OR day_rank=1 AND captured_at>=now()-make_interval(days=>$2) OR week_rank=1 AND captured_at>=now()-make_interval(weeks=>$3) OR month_rank=1 AND captured_at>=now()-make_interval(months=>$4)) AS keep FROM ranked) SELECT json_build_object('total',count(*),'kept',count(*) FILTER(WHERE keep),'pinned',count(*) FILTER(WHERE pinned),'candidates',(SELECT coalesce(jsonb_agg(row),'[]'::jsonb) FROM (SELECT snapshot_id,captured_at,label FROM planned WHERE NOT keep ORDER BY captured_at DESC,snapshot_id LIMIT 20) row),'removed',count(*)-count(*) FILTER(WHERE keep),'deletion_protected',true,'reclaimable_bytes',NULL,'read_only',true) FROM planned")
            .bind(device).bind(days).bind(weeks).bind(months).fetch_one(&mut *db).await?;
        self.restore_role().await?;
        Ok(Some(row.0))
    }

    pub(crate) async fn backup_grant(
        &mut self,
        source: Uuid,
        target: Uuid,
        token_hash: &str,
        token_cipher: &str,
    ) -> Result<Value, ApiError> {
        let user = self.session.id;
        let db = self.owner().await?;
        let devices = sqlx::query("SELECT id,revoked,backup_disposition FROM devices WHERE user_id=$1 AND id=ANY($2) ORDER BY id FOR UPDATE")
            .bind(user).bind(vec![source, target]).fetch_all(&mut *db).await?;
        let state = |id: Uuid| devices.iter().find(|row| row.get::<Uuid, _>("id") == id);
        if devices.len() != 2 || state(target).is_none_or(|row| row.get::<bool, _>("revoked")) {
            return Err(ApiError(StatusCode::NOT_FOUND, "Gerät nicht verfügbar."));
        }
        if state(source).is_some_and(|row| row.get::<&str, _>("backup_disposition") == "delete") {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Sicherung wurde zur Löschung bestimmt.",
            ));
        }
        sqlx::query("UPDATE backup_recovery SET revoked=true WHERE user_id=$1 AND source_device=$2 AND target_device=$3")
            .bind(user).bind(source).bind(target).execute(&mut *db).await?;
        let row: Json<Value> = sqlx::query_scalar("WITH created AS (INSERT INTO backup_recovery(id,user_id,source_device,target_device,token_hash,token_cipher,expires) VALUES ($1,$2,$3,$4,$5,$6,now()+interval '1 hour') RETURNING id,expires) SELECT row_to_json(created) FROM created")
            .bind(Uuid::new_v4()).bind(user).bind(source).bind(target).bind(token_hash).bind(token_cipher)
            .fetch_one(&mut *db).await?;
        self.restore_role().await?;
        Ok(row.0)
    }

    pub(crate) async fn backup_grants(&mut self) -> Result<Value, ApiError> {
        let user = self.session.id;
        let rows: Json<Value> = sqlx::query_scalar("SELECT coalesce(json_agg(q),'[]') FROM (SELECT id,source_device,target_device,expires,revoked FROM backup_recovery WHERE user_id=$1 ORDER BY created DESC LIMIT 100) q")
            .bind(user).fetch_one(self.owner().await?).await?;
        self.restore_role().await?;
        Ok(rows.0)
    }

    pub(crate) async fn backup_revoke(&mut self, id: Uuid) -> Result<(), ApiError> {
        let user = self.session.id;
        sqlx::query("UPDATE backup_recovery SET revoked=true WHERE id=$1 AND user_id=$2")
            .bind(id)
            .bind(user)
            .execute(self.owner().await?)
            .await?;
        self.restore_role().await?;
        Ok(())
    }

    /// Live grants delegated to this bridge device: (id, source, token cipher, expiry, name).
    pub(crate) async fn backup_targets(
        &mut self,
    ) -> Result<Vec<(Uuid, Uuid, String, f64, String)>, ApiError> {
        let (user, device) = (self.session.id, self.device_id()?);
        let rows = sqlx::query_as("SELECT r.id,r.source_device,r.token_cipher,extract(epoch FROM r.expires)::float8,d.name FROM backup_recovery r JOIN devices d ON d.id=r.source_device WHERE r.target_device=$1 AND r.user_id=$2 AND NOT r.revoked AND r.expires>now() ORDER BY r.created DESC LIMIT 20")
            .bind(device).bind(user).fetch_all(self.owner().await?).await?;
        self.restore_role().await?;
        Ok(rows)
    }

    async fn store_catalogue(
        db: &mut PgConnection,
        owner: Uuid,
        source: Uuid,
        reporter: Uuid,
        snapshots: &[Snapshot],
    ) -> Result<(), ApiError> {
        let disposition: Option<String> = sqlx::query_scalar(
            "SELECT backup_disposition FROM devices WHERE id=$1 AND user_id=$2 FOR SHARE",
        )
        .bind(source)
        .bind(owner)
        .fetch_optional(&mut *db)
        .await?;
        if disposition.is_none_or(|value| value == "delete") {
            return Err(ENDED);
        }
        for item in snapshots {
            sqlx::query("INSERT INTO backup_snapshots(device_id,snapshot_id,captured_at,logical_bytes,files,reported_by) VALUES($1,$2,$3::timestamptz,$4,$5,$6) ON CONFLICT(device_id,snapshot_id) DO UPDATE SET logical_bytes=coalesce(excluded.logical_bytes,backup_snapshots.logical_bytes),files=coalesce(excluded.files,backup_snapshots.files),reported_by=excluded.reported_by")
                .bind(source).bind(&item.id).bind(&item.captured_at).bind(item.logical_bytes).bind(item.files).bind(reporter)
                .execute(&mut *db).await?;
        }
        Ok(())
    }

    pub(crate) async fn backup_report_catalogue(
        &mut self,
        snapshots: &[Snapshot],
    ) -> Result<(), ApiError> {
        let (user, device) = (self.session.id, self.device_id()?);
        Self::store_catalogue(self.owner().await?, user, device, device, snapshots).await?;
        self.restore_role().await?;
        Ok(())
    }

    async fn grant_source(
        &mut self,
        identity: Uuid,
        status: bool,
    ) -> Result<(Uuid, Uuid), ApiError> {
        let (user, device) = (self.session.id, self.device_id()?);
        let sql = if status {
            "SELECT r.source_device,r.target_device FROM backup_recovery r JOIN devices d ON d.id=r.source_device WHERE r.id=$1 AND r.user_id=$2 AND r.target_device=$3 AND NOT r.revoked AND r.expires>now() AND d.backup_disposition!='delete' FOR SHARE OF r"
        } else {
            "SELECT source_device,target_device FROM backup_recovery WHERE id=$1 AND user_id=$2 AND target_device=$3 AND NOT revoked AND expires>now() FOR SHARE"
        };
        sqlx::query_as(sql)
            .bind(identity)
            .bind(user)
            .bind(device)
            .fetch_optional(self.owner().await?)
            .await?
            .ok_or(GRANT)
    }

    pub(crate) async fn recovery_catalogue(
        &mut self,
        identity: Uuid,
        snapshots: &[Snapshot],
    ) -> Result<(), ApiError> {
        let (source, _) = self.grant_source(identity, false).await?;
        let (user, device) = (self.session.id, self.device_id()?);
        Self::store_catalogue(&mut self.transaction, user, source, device, snapshots).await?;
        self.restore_role().await?;
        Ok(())
    }

    pub(crate) async fn recovery_status(
        &mut self,
        identity: Uuid,
        report: &Report,
    ) -> Result<(), ApiError> {
        let (source, target) = self.grant_source(identity, true).await?;
        recovery_activity(&mut self.transaction, source, target, report).await?;
        self.restore_role().await?;
        Ok(())
    }

    pub(crate) async fn backup_status(&mut self, report: &Report) -> Result<(), ApiError> {
        let device = self.device_id()?;
        device_activity(self.owner().await?, device, report).await?;
        self.restore_role().await?;
        Ok(())
    }
}

async fn checked(db: &mut PgConnection, report: &Report, device: Uuid) -> Result<(), ApiError> {
    if report.verify {
        sqlx::query("UPDATE backup_activity SET verification_started=coalesce(verification_started,clock_timestamp()) WHERE run=$1")
            .bind(report.run).execute(&mut *db).await?;
    }
    if report.state == "completed" && report.operation == "check" && report.full_check {
        sqlx::query("UPDATE backup_snapshots SET checked_at=now() WHERE device_id=$1 AND reported_at <= (SELECT verification_started FROM backup_activity WHERE run=$2)")
            .bind(device).bind(report.run).execute(&mut *db).await?;
    }
    Ok(())
}

async fn recovery_activity(
    db: &mut PgConnection,
    source: Uuid,
    target: Uuid,
    report: &Report,
) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("backup-activity:{}", report.run))
        .execute(&mut *db)
        .await?;
    let existing = sqlx::query(
        "SELECT device_id,target_device,operation,state FROM backup_activity WHERE run=$1",
    )
    .bind(report.run)
    .fetch_optional(&mut *db)
    .await?;
    if let Some(row) = existing {
        if row.try_get::<Uuid, _>("device_id")? != source
            || row.try_get::<Option<Uuid>, _>("target_device")? != Some(target)
            || row.try_get::<&str, _>("operation")? != report.operation
        {
            return Err(STALE);
        }
        let state: String = row.try_get("state")?;
        if state != "running" {
            if state == report.state {
                return Ok(());
            }
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Wiederherstellungslauf ist bereits abgeschlossen.",
            ));
        }
        sqlx::query(
            "UPDATE backup_activity SET state=$1,error=$2,full_check=$3,updated=now() WHERE run=$4",
        )
        .bind(&report.state)
        .bind(&report.error)
        .bind(report.full_check)
        .bind(report.run)
        .execute(&mut *db)
        .await?;
    } else {
        if report.state != "running" {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Wiederherstellungslauf zuerst starten.",
            ));
        }
        sqlx::query("INSERT INTO backup_activity(run,device_id,target_device,operation,state,full_check,error) VALUES($1,$2,$3,$4,$5,$6,$7)")
            .bind(report.run).bind(source).bind(target).bind(&report.operation).bind(&report.state).bind(report.full_check).bind(&report.error)
            .execute(&mut *db).await?;
    }
    if report.verify {
        sqlx::query("UPDATE backup_activity SET verification_started=coalesce(verification_started,clock_timestamp()) WHERE run=$1")
            .bind(report.run).execute(&mut *db).await?;
    }
    if report.state == "completed" && report.operation == "restore" {
        sqlx::query("UPDATE devices SET last_restore=now() WHERE id=$1")
            .bind(target)
            .execute(&mut *db)
            .await?;
    }
    if report.state == "completed" && report.operation == "check" && report.full_check {
        sqlx::query("UPDATE devices SET last_check=now() WHERE id=$1")
            .bind(source)
            .execute(&mut *db)
            .await?;
        sqlx::query("UPDATE backup_snapshots SET checked_at=now() WHERE device_id=$1 AND reported_at <= (SELECT verification_started FROM backup_activity WHERE run=$2)")
            .bind(source).bind(report.run).execute(&mut *db).await?;
    }
    Ok(())
}

async fn device_activity(
    db: &mut PgConnection,
    device: Uuid,
    report: &Report,
) -> Result<(), ApiError> {
    let row = sqlx::query("SELECT backup_run,backup_state,backup_operation,backup_error,backup_seen>now()-interval '15 minutes' AS active FROM devices WHERE id=$1 FOR UPDATE")
        .bind(device).fetch_one(&mut *db).await?;
    let run: Option<Uuid> = row.try_get("backup_run")?;
    let state: String = row.try_get("backup_state")?;
    let completed = || {
        ApiError(
            StatusCode::CONFLICT,
            "Dieser Sicherungslauf ist bereits abgeschlossen.",
        )
    };
    if report.state == "running" {
        if run == Some(report.run) && state != "running" {
            return Err(completed());
        }
        if run != Some(report.run)
            && state == "running"
            && row.try_get::<Option<bool>, _>("active")? == Some(true)
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Eine Sicherungsaktion läuft bereits.",
            ));
        }
        sqlx::query("UPDATE devices SET backup_run=$1,backup_state='running',backup_operation=$2,backup_seen=now(),backup_error='' WHERE id=$3")
            .bind(report.run).bind(&report.operation).bind(device).execute(&mut *db).await?;
    } else {
        if run != Some(report.run)
            || row
                .try_get::<Option<String>, _>("backup_operation")?
                .as_deref()
                != Some(report.operation.as_str())
        {
            return Err(STALE);
        }
        if state != "running" {
            if state == report.state {
                return Ok(());
            }
            return Err(completed());
        }
        let previous: String = row.try_get("backup_error")?;
        let error = if report.error == "client" && !previous.is_empty() {
            previous
        } else {
            report.error.clone()
        };
        let done = report.state == "completed";
        sqlx::query("UPDATE devices SET backup_state=$1,backup_seen=now(),backup_error=$2,last_backup=CASE WHEN $3 AND $4='backup' THEN now() ELSE last_backup END,last_check=CASE WHEN $3 AND $4='check' AND $5 THEN now() ELSE last_check END,last_restore=CASE WHEN $3 AND $4='restore' THEN now() ELSE last_restore END WHERE id=$6")
            .bind(&report.state).bind(error).bind(done).bind(&report.operation).bind(report.full_check).bind(device)
            .execute(&mut *db).await?;
    }
    let recorded = sqlx::query("INSERT INTO backup_activity(run,device_id,operation,state,full_check,error) VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(run) DO UPDATE SET state=excluded.state,error=excluded.error,full_check=excluded.full_check,updated=now() WHERE backup_activity.device_id=excluded.device_id AND backup_activity.operation=excluded.operation AND backup_activity.target_device IS NULL")
        .bind(report.run).bind(device).bind(&report.operation).bind(&report.state).bind(report.full_check).bind(&report.error)
        .execute(&mut *db).await?;
    if recorded.rows_affected() == 0 {
        return Err(STALE);
    }
    checked(db, report, device).await
}

/// Privileged repository bookkeeping for one restic request; never handed to app code.
pub(crate) struct BackupStore(Transaction<'static, Postgres>);

/// Authenticated restic caller: owner, source device and whether a recovery grant is used.
pub(crate) struct Principal {
    pub user: Uuid,
    pub device: Uuid,
    pub recovery: bool,
}

/// Cross-process single upload slot, the same advisory key the Python upload middleware takes.
pub(crate) struct UploadFence(Transaction<'static, Postgres>);

impl UploadFence {
    pub(crate) async fn release(self) {
        let _ = self.0.rollback().await;
    }
}

impl Database {
    /// Bridge identity without a capability requirement (recovery delegations and targets).
    pub(crate) async fn begin_bridge_device(
        &self,
        headers: &HeaderMap,
    ) -> Result<RequestTransaction, Error> {
        let value = single_header(headers, "authorization").ok_or(Error::MissingDeviceToken)?;
        let (scheme, token) = value.split_once(' ').unwrap_or((value, ""));
        if !scheme.eq_ignore_ascii_case("bearer") {
            return Err(Error::MissingDeviceToken);
        }
        if token.is_empty() || token.chars().count() > 200 {
            return Err(Error::InvalidDeviceToken);
        }
        let hash = digest(token);
        let mut tx = self.transaction().await?;
        let user = sqlx::query("SELECT u.id,u.name FROM users u WHERE u.active AND EXISTS(SELECT 1 FROM devices d WHERE d.user_id=u.id AND NOT d.revoked AND d.token_hash=$1) FOR SHARE OF u")
            .bind(&hash).fetch_optional(&mut *tx).await?.ok_or(Error::RevokedDeviceToken)?;
        let id: Uuid = user.try_get("id")?;
        let device = sqlx::query("SELECT id,capabilities FROM devices WHERE user_id=$1 AND NOT revoked AND token_hash=$2 FOR UPDATE")
            .bind(id).bind(&hash).fetch_optional(&mut *tx).await?.ok_or(Error::RevokedDeviceToken)?;
        let device_id: Uuid = device.try_get("id")?;
        sqlx::query("UPDATE devices SET last_seen=now() WHERE id=$1")
            .bind(device_id)
            .execute(&mut *tx)
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(id.to_string())
            .execute(&mut *tx)
            .await?;
        Ok(RequestTransaction {
            session: Session {
                id,
                name: user.try_get("name")?,
                email: String::new(),
                csrf: String::new(),
                admin: false,
                device: Device::Paired(device_id),
                capabilities: device.try_get("capabilities")?,
            },
            transaction: tx,
            automation_origin: vec![],
            tool_scope: None,
            closed: Default::default(),
            _held: Default::default(),
        })
    }

    /// The device's own backup key, or else a live read-only recovery delegation for `device`.
    pub(crate) async fn backup_principal(
        &self,
        token: &str,
        device: Uuid,
    ) -> Result<Principal, ApiError> {
        let hash = digest(token);
        let mut tx = self.transaction().await?;
        if !token.is_empty() && token.chars().count() <= 200 {
            let user: Option<Uuid> = sqlx::query_scalar("SELECT u.id FROM users u WHERE u.active AND EXISTS(SELECT 1 FROM devices d WHERE d.user_id=u.id AND NOT d.revoked AND d.backup_hash=$1) FOR SHARE OF u")
                .bind(&hash).fetch_optional(&mut *tx).await?;
            let row = match user {
                Some(user) => sqlx::query("SELECT id,capabilities FROM devices WHERE user_id=$1 AND NOT revoked AND backup_hash=$2 FOR UPDATE")
                    .bind(user).bind(&hash).fetch_optional(&mut *tx).await?.map(|row| (user, row)),
                None => None,
            };
            if let Some((user, row)) = row {
                if !row
                    .try_get::<Vec<String>, _>("capabilities")?
                    .iter()
                    .any(|value| value == "backup")
                {
                    return Err(ApiError(
                        StatusCode::FORBIDDEN,
                        "Sicherungszugriff ist nicht freigegeben.",
                    ));
                }
                let id: Uuid = row.try_get("id")?;
                sqlx::query("UPDATE devices SET last_seen=now() WHERE id=$1")
                    .bind(id)
                    .execute(&mut *tx)
                    .await?;
                tx.commit().await?;
                return Ok(Principal {
                    user,
                    device: id,
                    recovery: false,
                });
            }
        }
        let row: Option<(Uuid, Uuid)> = sqlx::query_as("SELECT r.user_id,r.source_device FROM backup_recovery r JOIN users u ON u.id=r.user_id JOIN devices d ON d.id=r.target_device WHERE r.token_hash=$1 AND r.source_device=$2 AND NOT r.revoked AND r.expires>now() AND u.active AND NOT d.revoked AND d.user_id=r.user_id")
            .bind(&hash).bind(device).fetch_optional(&mut *tx).await?;
        tx.commit().await?;
        let (user, device) = row.ok_or(ApiError(
            StatusCode::UNAUTHORIZED,
            "Wiederherstellungszugang abgelaufen oder widerrufen.",
        ))?;
        Ok(Principal {
            user,
            device,
            recovery: true,
        })
    }

    pub(crate) async fn backup_store(&self) -> Result<BackupStore, ApiError> {
        Ok(BackupStore(self.transaction().await?))
    }

    /// Transport failures stay distinct from device-reported states; only a running action changes.
    pub(crate) async fn transfer_status(&self, device: Uuid, error: &str) {
        let Ok(mut tx) = self.transaction().await else {
            return;
        };
        let result = async {
            sqlx::query("UPDATE devices SET backup_seen=now(),backup_error=CASE WHEN $1='' THEN backup_error ELSE $1 END WHERE id=$2 AND backup_state='running'")
                .bind(error).bind(device).execute(&mut *tx).await?;
            tx.commit().await
        }
        .await;
        if let Err(error) = result {
            crate::telemetry::database_failure(&error);
        }
    }

    pub(crate) async fn upload_fence(&self, lock: bool) -> Result<UploadFence, ApiError> {
        let mut tx = self.transaction().await?;
        let acquired: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock($1)")
            .bind(if lock { 86249063_i64 } else { 86249062 })
            .fetch_one(&mut *tx)
            .await?;
        if !acquired {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Eine Übertragung läuft bereits. Bitte erneut versuchen.",
            ));
        }
        let stats = rustix::fs::statvfs(std::env::temp_dir()).map_err(|_| {
            ApiError(
                StatusCode::INSUFFICIENT_STORAGE,
                "Nicht genügend temporärer Speicher für die Übertragung.",
            )
        })?;
        if stats.f_bavail * stats.f_frsize < if lock { 4096 } else { 136 * 1024 * 1024 } {
            return Err(ApiError(
                StatusCode::INSUFFICIENT_STORAGE,
                "Nicht genügend temporärer Speicher für die Übertragung.",
            ));
        }
        Ok(UploadFence(tx))
    }
}

impl BackupStore {
    pub(crate) async fn placement(&mut self, device: Uuid) -> Result<String, ApiError> {
        Ok(
            sqlx::query_scalar("SELECT backup_target FROM devices WHERE id=$1")
                .bind(device)
                .fetch_one(&mut *self.0)
                .await?,
        )
    }

    pub(crate) async fn target(&mut self, id: &str) -> Result<Target, ApiError> {
        let row = sqlx::query("SELECT id,kind,checked_at IS NOT NULL AS checked,config_cipher FROM storage_targets WHERE id=$1")
            .bind(id).fetch_optional(&mut *self.0).await?
            .ok_or(ApiError(StatusCode::SERVICE_UNAVAILABLE, "Speicherziel nicht verfügbar."))?;
        Ok(Target {
            id: row.try_get("id")?,
            kind: row.try_get("kind")?,
            checked: row.try_get("checked")?,
            config: row.try_get("config_cipher")?,
        })
    }

    pub(crate) async fn backup_class(&mut self) -> Result<Target, ApiError> {
        let id: String =
            sqlx::query_scalar("SELECT target_id FROM storage_classes WHERE name='backup'")
                .fetch_optional(&mut *self.0)
                .await?
                .ok_or(ApiError(
                    StatusCode::CONFLICT,
                    "Bitte zuerst Speicher einrichten: Backups.",
                ))?;
        self.target(&id).await
    }

    /// Repin only a repository that was never initialized; existing backups stay where they are.
    pub(crate) async fn repin(
        &mut self,
        device: Uuid,
        previous: &str,
        next: &str,
    ) -> Result<String, ApiError> {
        sqlx::query("UPDATE devices SET backup_target=$1 WHERE id=$2 AND backup_target=$3")
            .bind(next)
            .bind(device)
            .bind(previous)
            .execute(&mut *self.0)
            .await?;
        self.placement(device).await
    }

    /// Serializes repository writes per device and rejects ended or revoked access.
    pub(crate) async fn fence(
        &mut self,
        device: Uuid,
        owner: Uuid,
        recovery: bool,
    ) -> Result<(), ApiError> {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("backup:{device}"))
            .execute(&mut *self.0)
            .await?;
        let row: Option<(bool, String)> = sqlx::query_as(
            "SELECT revoked,backup_disposition FROM devices WHERE id=$1 AND user_id=$2 FOR SHARE",
        )
        .bind(device)
        .bind(owner)
        .fetch_optional(&mut *self.0)
        .await?;
        match row {
            Some((revoked, disposition)) if disposition != "delete" && (!revoked || recovery) => {
                Ok(())
            }
            _ => Err(ApiError(
                StatusCode::FORBIDDEN,
                "Sicherungszugriff beendet.",
            )),
        }
    }

    pub(crate) async fn listing(
        &mut self,
        device: Uuid,
        kind: &str,
    ) -> Result<Vec<(String, i64)>, ApiError> {
        Ok(sqlx::query_as("SELECT split_part(path,'/',2),size FROM storage_backup_objects WHERE device_id=$1 AND path LIKE $2 ORDER BY path")
            .bind(device).bind(format!("{kind}/%")).fetch_all(&mut *self.0).await?)
    }

    pub(crate) async fn existing(
        &mut self,
        device: Uuid,
        path: &str,
    ) -> Result<Option<(i64, String)>, ApiError> {
        Ok(sqlx::query_as(
            "SELECT size,sha256 FROM storage_backup_objects WHERE device_id=$1 AND path=$2",
        )
        .bind(device)
        .bind(path)
        .fetch_optional(&mut *self.0)
        .await?)
    }

    pub(crate) async fn used(&mut self, device: Uuid) -> Result<i64, ApiError> {
        Ok(sqlx::query_scalar(
            "SELECT coalesce(sum(size),0)::bigint FROM storage_backup_objects WHERE device_id=$1",
        )
        .bind(device)
        .fetch_one(&mut *self.0)
        .await?)
    }

    pub(crate) async fn record(
        &mut self,
        device: Uuid,
        path: &str,
        size: i64,
        sha256: &str,
    ) -> Result<(), ApiError> {
        sqlx::query(
            "INSERT INTO storage_backup_objects(device_id,path,size,sha256) VALUES ($1,$2,$3,$4)",
        )
        .bind(device)
        .bind(path)
        .bind(size)
        .bind(sha256)
        .execute(&mut *self.0)
        .await?;
        Ok(())
    }

    pub(crate) async fn forget(
        &mut self,
        device: Uuid,
        path: &str,
        target: &str,
        key: &str,
    ) -> Result<(), ApiError> {
        sqlx::query("DELETE FROM storage_objects WHERE target_id=$1 AND key=$2")
            .bind(target)
            .bind(key)
            .execute(&mut *self.0)
            .await?;
        sqlx::query("DELETE FROM storage_backup_objects WHERE device_id=$1 AND path=$2")
            .bind(device)
            .bind(path)
            .execute(&mut *self.0)
            .await?;
        Ok(())
    }

    /// The persisted LUMOBJ01 header; `None` means a plaintext (unencrypted) object.
    pub(crate) async fn header(
        &mut self,
        target: &str,
        key: &str,
    ) -> Result<Option<Vec<u8>>, ApiError> {
        Ok(sqlx::query_scalar::<_, Option<Vec<u8>>>(
            "SELECT header FROM storage_objects WHERE target_id=$1 AND key=$2",
        )
        .bind(target)
        .bind(key)
        .fetch_optional(&mut *self.0)
        .await?
        .flatten())
    }

    pub(crate) async fn commit(self) -> Result<(), ApiError> {
        self.0.commit().await?;
        Ok(())
    }
}

impl Database {
    /// Same reservation/encoding writer as every other object; caller holds the repository fence.
    pub(crate) async fn put_backup_object(
        &self,
        target: &str,
        key: &str,
        source: std::fs::File,
    ) -> Result<(), ApiError> {
        crate::file_write::put(&self.storage_url, target, key, source, false).await
    }
}
