//! Capture time is a wall clock. Only an unzoned movie header represents a UTC instant.
use crate::{access::RequestTransaction, api::ApiError};
use jiff::{
    Timestamp,
    civil::{Date, DateTime},
    tz::TimeZone,
};
use serde_json::{Value, json};
use uuid::Uuid;

pub const WALL: &str = "%Y:%m:%d %H:%M:%S";

pub fn valid(dt: DateTime, through: Date) -> bool {
    dt.year() > 0
        && dt.date() <= through
        && !matches!((dt.year(), dt.month(), dt.day()), (1904 | 1970, 1, 1))
}

fn filename(name: &str, through: Date) -> Option<DateTime> {
    let bytes = name.as_bytes();
    for (i, byte) in bytes.iter().enumerate() {
        if !byte.is_ascii_digit() || i > 0 && bytes[i - 1].is_ascii_digit() {
            continue;
        }
        let dashed = bytes.get(i + 4) == Some(&b'-');
        let end = i + if dashed { 10 } else { 8 };
        if !bytes.get(end).is_some_and(u8::is_ascii_digit)
            && let Some(text) = name.get(i..end)
            && let Ok(day) = Date::strptime(if dashed { "%F" } else { "%Y%m%d" }, text)
            && day.year() >= 1990
            && day <= through
            && day
                .strftime(if dashed { "%F" } else { "%Y%m%d" })
                .to_string()
                == text
        {
            return Some(day.at(0, 0, 0, 0));
        }
    }
    None
}

/// `kept`: the time already known for this file, which the reader before this one found in it.
fn resolve(
    data: &mut Value,
    name: &str,
    kept: Option<&str>,
    zone: TimeZone,
    now: Timestamp,
) -> Option<DateTime> {
    // A camera east of the saved zone may already be in tomorrow.
    let today = now.to_zoned_datetime(zone.clone()).date();
    let through = today.tomorrow().unwrap_or(today);
    let parse = |s: &str| DateTime::strptime(WALL, s).ok();
    let clock = data["captured_local"]
        .as_str()
        .and_then(parse)
        .or_else(|| {
            let utc = data["captured_utc"].as_str()?.parse::<Timestamp>().ok()?;
            valid(utc.to_zoned_datetime(TimeZone::UTC).datetime(), through)
                .then(|| utc.to_zoned_datetime(zone).datetime())
        })
        .filter(|time| valid(*time, through))
        // It stays where this reader finds no time in the file, so reading again takes no date away.
        .or_else(|| kept.and_then(parse).filter(|time| valid(*time, through)));
    let fields = data.as_object_mut()?;
    for key in ["captured_local", "captured_utc", "captured_source"] {
        fields.remove(key);
    }
    let (time, source) = match clock {
        Some(dt) => (dt, "file"),
        None => (filename(name, through)?, "name"),
    };
    data["captured_local"] = json!(time.strftime(WALL).to_string());
    data["captured_source"] = json!(source);
    Some(time)
}

/// Called with the original locked, in the transaction publishing the Photos row.
/// A variant inherits only capture facts, never a preview, comparison hash or playback ID.
pub(crate) async fn publish(
    tx: &mut RequestTransaction,
    id: Uuid,
    data: &mut Value,
) -> Result<(), ApiError> {
    type Known = (
        String,
        Option<String>,
        Option<sqlx::types::Json<Value>>,
        Option<String>,
    );
    let (name, zone, parent, kept): Known = sqlx::query_as(
        "SELECT f.name,(SELECT delivery->>'timezone' FROM notification_preferences WHERE user_id=lumen_uid()),
          (SELECT p.metadata FROM photo_variants v JOIN photos p ON p.file_id=v.source_id
           WHERE v.file_id=f.id AND p.processor_version>=2),
          (SELECT to_char(f.taken,'YYYY:MM:DD HH24:MI:SS') FROM photos WHERE file_id=f.id
           AND metadata->>'captured_source' IS DISTINCT FROM 'name')
         FROM files f WHERE f.id=$1")
        .bind(id).fetch_one(tx.connection()).await?;
    let time = if let Some(parent) = parent {
        for key in [
            "captured_local",
            "captured_source",
            "make",
            "model",
            "latitude",
            "longitude",
        ] {
            if let Some(value) = parent.get(key) {
                data[key] = value.clone();
            } else if let Some(fields) = data.as_object_mut() {
                fields.remove(key);
            }
        }
        data["captured_local"]
            .as_str()
            .and_then(|s| DateTime::strptime(WALL, s).ok())
    } else {
        let zone = zone_of(zone);
        let clock = resolve(data, &name, kept.as_deref(), zone.clone(), Timestamp::now());
        imported(tx, id, data, clock, zone).await?
    };
    sqlx::query("UPDATE files SET taken=$2::text::timestamp WHERE id=$1 AND taken IS DISTINCT FROM $2::text::timestamp")
        .bind(id).bind(time.map(|dt|dt.to_string())).execute(tx.connection()).await?;
    Ok(())
}

/// Read from the same verified private copy as a preview. Storage errors leave the
/// version alone. A readable object with bad tags gets a definitive (possibly empty) result.
pub(crate) async fn refresh(
    db: &crate::access::Database,
    file: Uuid,
    actor: Uuid,
) -> Result<(), ApiError> {
    use crate::{file_copy::STORAGE, file_write::io_error, photo_catalog::mimes};
    let mut tx = db.begin_photo_background(file, actor).await?;
    let sql = "SELECT jsonb_build_object('size',size,'sha256',sha256,'mime',mime) FROM files f
        WHERE id=$1 AND current AND purpose='user' AND mime=ANY($2)
        AND folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))
        AND NOT EXISTS (SELECT FROM photos WHERE file_id=f.id AND processor_version>=2)";
    let Some(sqlx::types::Json(row)) = sqlx::query_scalar::<_, sqlx::types::Json<Value>>(sql)
        .bind(file)
        .bind(mimes())
        .fetch_optional(tx.connection())
        .await?
    else {
        return Ok(());
    };
    let location = tx.file_storage(file).await?;
    tx.commit().await?;
    // The clock alone reads, one file at a time, so one name serves: what a hard end left under it goes first.
    let root = crate::photo_import_job::root()?;
    let _ = std::fs::remove_dir_all(root.join("capture"));
    let work = tempfile::Builder::new()
        .prefix("capture")
        .rand_bytes(0)
        .tempdir_in(root)
        .map_err(io_error)?;
    let output = std::fs::File::create_new(work.path().join("original")).map_err(io_error)?;
    let stored = crate::file_storage::Object::open(location).await?;
    crate::file_copy::verified(stored, &row, Some(output), true).await?;
    let child = tokio::process::Command::new(std::env::current_exe().map_err(io_error)?)
        .arg("photo-codec")
        .arg(work.path())
        .arg(std::process::id().to_string())
        .arg("metadata")
        .arg(row["mime"].as_str().ok_or(STORAGE)?)
        .env_clear()
        .kill_on_drop(true)
        .output()
        .await
        .map_err(io_error)?;
    if !child.status.success() {
        return Err(STORAGE);
    }
    let mut data: Value =
        serde_json::from_slice(child.stdout.strip_prefix(b"result:").ok_or(STORAGE)?)
            .map_err(|_| STORAGE)?;
    let mut tx = db.begin_photo_background(file, actor).await?;
    let locked = sqlx::query(sqlx::AssertSqlSafe(format!("{sql} FOR UPDATE")))
        .bind(file)
        .bind(mimes())
        .fetch_optional(tx.connection())
        .await?;
    if locked.is_none() {
        return Ok(());
    }
    publish(&mut tx, file, &mut data).await?;
    sqlx::query("INSERT INTO photos(file_id,data_owner,metadata,processor_version)
      SELECT f.id,f.data_owner,$2,2 FROM files f WHERE f.id=$1
      ON CONFLICT(file_id) DO UPDATE SET metadata=(photos.metadata-'captured_local'-'captured_source')||excluded.metadata,processor_version=2
      WHERE photos.processor_version<2")
        .bind(file).bind(sqlx::types::Json(data)).execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(())
}

async fn imported(
    tx: &mut RequestTransaction,
    file: Uuid,
    data: &mut Value,
    clock: Option<DateTime>,
    zone: TimeZone,
) -> Result<Option<DateTime>, ApiError> {
    // What the earlier delivery said fills first; a later one only what is still empty.
    let rows: Vec<sqlx::types::Json<Value>> = sqlx::query_scalar("SELECT i.facts FROM photo_import_items i JOIN photo_imports p ON p.id=i.import_id WHERE i.file_id=$1 AND i.state IN ('imported','duplicate') AND i.role='media' AND i.facts IS NOT NULL ORDER BY p.created,i.position").bind(file).fetch_all(tx.connection()).await?;
    let mut time = clock;
    for facts in rows {
        time = apply(tx, file, &facts, data, time, zone.clone()).await?;
    }
    Ok(time)
}

/// A note that arrives for a photo Lumen has already. Where the photo is still to be made, its preview fills time and
/// place; else no preview runs again and they are filled here. What the photo has stays. `true` when it adds something.
pub(crate) async fn supplement(
    tx: &mut RequestTransaction,
    file: Uuid,
    facts: &Value,
) -> Result<bool, ApiError> {
    type Made = (sqlx::types::Json<Value>, Option<String>, Option<String>);
    let made: Option<Made> = sqlx::query_as(
        "SELECT p.metadata,to_char(f.taken,'YYYY:MM:DD HH24:MI:SS'),(SELECT delivery->>'timezone' FROM notification_preferences WHERE user_id=lumen_uid())
         FROM files f JOIN photos p ON p.file_id=f.id WHERE f.id=$1",
    )
    .bind(file)
    .fetch_optional(tx.connection())
    .await?;
    let Some((sqlx::types::Json(mut data), taken, zone)) = made else {
        return Ok(located(facts).is_some() || !facts["photoTakenTime"]["timestamp"].is_null());
    };
    let clock = taken.and_then(|s| DateTime::strptime(WALL, &s).ok());
    // A time without a named source is the camera's.
    if clock.is_some() && data["captured_source"].is_null() {
        data["captured_source"] = json!("file");
    }
    let before = data.clone();
    let time = apply(tx, file, facts, &mut data, clock, zone_of(zone)).await?;
    if data == before && time == clock {
        return Ok(false);
    }
    sqlx::query("UPDATE photos SET metadata=$2 WHERE file_id=$1")
        .bind(file)
        .bind(sqlx::types::Json(data))
        .execute(tx.connection())
        .await?;
    sqlx::query("UPDATE files SET taken=$2::text::timestamp WHERE id=$1 AND taken IS DISTINCT FROM $2::text::timestamp")
        .bind(file)
        .bind(time.map(|dt| dt.to_string()))
        .execute(tx.connection())
        .await?;
    Ok(true)
}

fn zone_of(saved: Option<String>) -> TimeZone {
    saved
        .and_then(|s| TimeZone::get(&s).ok())
        .unwrap_or(TimeZone::UTC)
}

fn located(facts: &Value) -> Option<(f64, f64)> {
    ["geoData", "geoDataExif"].iter().find_map(|key| {
        let (lat, lon) = (
            facts[key]["latitude"].as_f64()?,
            facts[key]["longitude"].as_f64()?,
        );
        (lat.abs() <= 90.0 && lon.abs() <= 180.0 && (lat != 0.0 || lon != 0.0))
            .then_some((lat, lon))
    })
}

/// What one note fills of time and place.
async fn apply(
    tx: &mut RequestTransaction,
    file: Uuid,
    facts: &Value,
    data: &mut Value,
    clock: Option<DateTime>,
    zone: TimeZone,
) -> Result<Option<DateTime>, ApiError> {
    if data["latitude"].is_null()
        && data["longitude"].is_null()
        && let Some((lat, lon)) = located(facts)
    {
        data["latitude"] = json!(lat);
        data["longitude"] = json!(lon);
    }
    let stamp = &facts["photoTakenTime"]["timestamp"];
    let Some(time) = stamp
        .as_i64()
        .or_else(|| stamp.as_str()?.parse().ok())
        .and_then(|s| Timestamp::new(s, 0).ok())
        .map(|s| s.to_zoned_datetime(zone.clone()).datetime())
        .filter(|date| valid(*date, Timestamp::now().to_zoned_datetime(zone).date()))
    else {
        return Ok(clock);
    };
    // The camera's time and one an earlier note gave stay; a time read from the name alone is none.
    let kept = match data["captured_source"].as_str() {
        Some("file") => "Kamerazeit beibehalten.",
        Some("import") => "Vorhandene Aufnahmezeit behalten.",
        _ => {
            data["captured_local"] = json!(time.strftime(WALL).to_string());
            data["captured_source"] = json!("import");
            return Ok(Some(time));
        }
    };
    if let Some(camera) = clock
        && camera != time
    {
        sqlx::query("UPDATE photo_import_items SET notice=concat_ws(' ',nullif(notice,''),$4),stamp=CASE WHEN $4='Kamerazeit beibehalten.' THEN jsonb_build_object('camera',$2::text,'export',$3::text) ELSE stamp END WHERE file_id=$1 AND role='media' AND state IN ('imported','duplicate') AND strpos(notice,$4)=0")
            .bind(file).bind(camera.to_string()).bind(time.to_string()).bind(kept).execute(tx.connection()).await?;
    }
    Ok(clock)
}
