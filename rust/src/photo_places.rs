//! Bounded local GeoNames lookup; no coordinates are sent to another service.
use crate::{
    access::{Database, Device, Error, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    photo_catalog::{ELIGIBLE, mimes},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{collections::HashMap, io::Read, sync::OnceLock};
type Place = (i64, String, String, f64, f64);
type Cells = HashMap<(i32, i32), Vec<Place>>;
const LIMIT: u64 = 24 * 1024 * 1024;
static CITIES: OnceLock<Cells> = OnceLock::new();
fn index() -> Cells {
    let load = || -> Option<Cells> {
        let source = std::fs::File::open("server/photo-data/cities1000.json.gz").ok()?;
        let mut raw = Vec::new();
        flate2::read::GzDecoder::new(source)
            .take(LIMIT + 1)
            .read_to_end(&mut raw)
            .ok()?;
        if raw.len() as u64 > LIMIT {
            return None;
        }
        let rows: Vec<Place> = serde_json::from_slice(&raw).ok()?;
        let mut cells = Cells::new();
        for place in rows {
            if !place.3.is_finite()
                || !place.4.is_finite()
                || !(-90.0..=90.0).contains(&place.3)
                || !(-180.0..=180.0).contains(&place.4)
            {
                return None;
            }
            cells
                .entry((
                    place.3.floor() as i32,
                    ((place.4 + 180.0).rem_euclid(360.0) - 180.0).floor() as i32,
                ))
                .or_default()
                .push(place);
        }
        Some(cells)
    };
    load().unwrap_or_else(|| {
        eprintln!("Local photo place database is unavailable");
        Cells::new()
    })
}
fn nearby(cells: &Cells, latitude: f64, longitude: f64) -> Value {
    if !latitude.is_finite()
        || !longitude.is_finite()
        || !(-90.0..=90.0).contains(&latitude)
        || !(-180.0..=180.0).contains(&longitude)
    {
        return Value::Null;
    }
    let longitude = (longitude + 180.0).rem_euclid(360.0) - 180.0;
    let angle = 25.0_f64 / 6371.0;
    let delta_lat = angle.to_degrees();
    let delta_lon = if latitude.abs() + delta_lat >= 90.0 {
        180.0
    } else {
        (angle.sin() / latitude.to_radians().cos())
            .asin()
            .to_degrees()
    };
    let mut best = Value::Null;
    let mut distance = 25.0;
    let mut longitudes = ((longitude - delta_lon).floor() as i32
        ..=(longitude + delta_lon).floor() as i32)
        .map(|c| (c + 180).rem_euclid(360) - 180)
        .collect::<Vec<_>>();
    longitudes.sort_unstable();
    longitudes.dedup();
    for lat_cell in ((latitude - delta_lat).floor() as i32).max(-90)
        ..=((latitude + delta_lat).floor() as i32).min(90)
    {
        for lon_cell in &longitudes {
            for (id, name, country, lat, lon) in
                cells.get(&(lat_cell, *lon_cell)).into_iter().flatten()
            {
                let h = ((lat - latitude).to_radians() / 2.0).sin().powi(2)
                    + latitude.to_radians().cos()
                        * lat.to_radians().cos()
                        * ((lon - longitude).to_radians() / 2.0).sin().powi(2);
                let km = 12742.0 * h.clamp(0.0, 1.0).sqrt().asin();
                if km < distance {
                    distance = km;
                    best = json!({"id":id,"name":name,"country":country,"distance_km":(km*10.0).round_ties_even()/10.0,"source":"GeoNames"});
                }
            }
        }
    }
    best
}
pub(crate) async fn places(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = params.get("after");
    if after.is_some_and(|v| v.chars().count() > 20) {
        return Err(invalid());
    }
    let sql = format!(
        "WITH located AS (SELECT f.id,p.metadata,(floor((p.metadata->>'latitude')::numeric*10)::int::text||':'||floor((p.metadata->>'longitude')::numeric*10)::int::text) AS place FROM files f JOIN photos p ON p.file_id=f.id WHERE {ELIGIBLE} AND jsonb_typeof(p.metadata->'latitude')='number' AND jsonb_typeof(p.metadata->'longitude')='number' AND (p.metadata->>'latitude')::numeric BETWEEN -90 AND 90 AND (p.metadata->>'longitude')::numeric BETWEEN -180 AND 180) SELECT jsonb_build_object('id',place,'count',count(*),'latitude',avg((metadata->>'latitude')::float),'longitude',avg((metadata->>'longitude')::float),'cover_id',(array_agg(id ORDER BY id))[1]) FROM located WHERE ($2::text IS NULL OR place>$2) GROUP BY place ORDER BY place LIMIT 101"
    );
    let mut rows = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(after)
        .fetch_all(tx.connection())
        .await?
        .into_iter()
        .map(|v| v.0)
        .collect::<Vec<_>>();
    tx.commit().await?;
    let next = if rows.len() > 100 {
        rows.truncate(100);
        rows.last().map(|v| v["id"].clone())
    } else {
        None
    };
    let rows = tokio::task::spawn_blocking(move || {
        let cells = CITIES.get_or_init(index);
        for row in &mut rows {
            row["locality"] = nearby(
                cells,
                row["latitude"].as_f64().unwrap_or(f64::NAN),
                row["longitude"].as_f64().unwrap_or(f64::NAN),
            );
        }
        rows
    })
    .await
    .map_err(|_| crate::access::Error::Database)?;
    Ok(Json(json!({"items":rows,"next_cursor":next})))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn locality_handles_dateline_poles_invalid_and_bundled_zurich() {
        let mut cells = Cells::new();
        cells.insert(
            (0, -180),
            vec![(1, "Date line".into(), "FJ".into(), 0.0, -179.99)],
        );
        cells.insert(
            (89, 170),
            vec![(2, "Pole".into(), "".into(), 89.999, 170.0)],
        );
        assert_eq!(nearby(&cells, 0.0, 179.99)["id"], 1);
        assert_eq!(nearby(&cells, 89.999, -20.0)["id"], 2);
        assert!(nearby(&cells, f64::NAN, 0.0).is_null());
        assert!(nearby(&cells, 91.0, 0.0).is_null());
    }
}
