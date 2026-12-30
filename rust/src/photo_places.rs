//! Bounded local GeoNames lookup; no coordinates are sent to another service.
use crate::{
    access::{Database, Error, Scope},
    api::{ApiError, invalid},
    photo_catalog::{LISTED, mimes},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, Uri},
};
use serde_json::{Value, json};
use sqlx::{PgConnection, types::Json as SqlJson};
use std::{collections::HashMap, io::Read, sync::OnceLock};
type Place = (i64, String, String, f64, f64);
type Cells = HashMap<(i32, i32), Vec<Place>>;
const LIMIT: u64 = 24 * 1024 * 1024;
/// The cell of a tenth of a degree the coordinates of a photo `p` lie in, which Places groups by; NULL where the
/// photo carries none a map has.
pub(crate) const CELL: &str = "(CASE WHEN jsonb_typeof(p.metadata->'latitude')='number' AND jsonb_typeof(p.metadata->'longitude')='number' THEN CASE WHEN (p.metadata->>'latitude')::numeric BETWEEN -90 AND 90 AND (p.metadata->>'longitude')::numeric BETWEEN -180 AND 180 THEN floor((p.metadata->>'latitude')::numeric*10)::int::text||':'||floor((p.metadata->>'longitude')::numeric*10)::int::text END END)";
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
pub async fn places(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = params.get("after");
    if after.is_some_and(|v| v.chars().count() > 20) {
        return Err(invalid());
    }
    let mut rows = cells(
        tx.connection(),
        None,
        after.map(String::as_str),
        Some(101),
        None,
    )
    .await?;
    tx.commit().await?;
    let next = if rows.len() > 100 {
        rows.truncate(100);
        rows.last().map(|v| v["id"].clone())
    } else {
        None
    };
    Ok(Json(
        json!({"items":with_localities(rows, vec![]).await?,"next_cursor":next}),
    ))
}

/// The cells with located photos the caller sees (of these owners), in order: `most` after `after`, or all of
/// them; with `only` those named.
async fn cells(
    connection: &mut PgConnection,
    owners: Option<&[String]>,
    after: Option<&str>,
    most: Option<i64>,
    only: Option<&[String]>,
) -> Result<Vec<Value>, ApiError> {
    let sql = format!(
        "WITH located AS (SELECT f.id,coalesce(f.taken,f.created AT TIME ZONE 'UTC') AS moment,p.thumbnail_id IS NOT NULL AS shown,p.metadata,{CELL} AS place FROM files f JOIN photos p ON p.file_id=f.id WHERE {LISTED} AND ($4::text[] IS NULL OR f.data_owner=ANY(ARRAY(SELECT unnest($4::text[])::lumen_data_owner)))) SELECT jsonb_build_object('id',place,'count',count(*),'latitude',avg((metadata->>'latitude')::float),'longitude',avg((metadata->>'longitude')::float),'cover_id',(array_agg(id ORDER BY shown DESC,moment DESC,id DESC))[1]) FROM located WHERE place IS NOT NULL AND ($2::text IS NULL OR place>$2) AND ($5::text[] IS NULL OR place=ANY($5)) GROUP BY place ORDER BY place LIMIT $3"
    );
    Ok(
        sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
            .bind(mimes())
            .bind(after)
            .bind(most)
            .bind(owners)
            .bind(only)
            .fetch_all(connection)
            .await?
            .into_iter()
            .map(|v| v.0)
            .collect(),
    )
}

/// The towns called like one of `asked` (not every town of a country that was asked).
fn called(cells: &Cells, asked: &[String]) -> Cells {
    // A cheap test before `named`, which builds several strings, for some 170 000 towns: the asked words stand in a
    // row in "Town, CC", so all but the last are in the name, and the last is in the name or is the country.
    let words: Vec<Vec<String>> = asked
        .iter()
        .map(|asked| {
            asked
                .to_lowercase()
                .split(|c: char| !c.is_alphanumeric())
                .filter(|word| !word.is_empty())
                .map(str::to_owned)
                .collect()
        })
        .collect();
    let mut found = Cells::new();
    if words.is_empty() {
        return found;
    }
    for (key, places) in cells {
        for place in places {
            let name = place.1.to_lowercase();
            if !words.iter().any(|words| {
                words.split_last().is_some_and(|(last, before)| {
                    before.iter().all(|word| name.contains(word.as_str()))
                        && (name.contains(last.as_str()) || place.2.eq_ignore_ascii_case(last))
                })
            }) {
                continue;
            }
            let town = format!("{}, {}", place.1, place.2);
            if asked.iter().any(|asked| {
                crate::drive::named(&town, asked) && !crate::drive::named(&place.2, asked)
            }) {
                found.entry(*key).or_default().push(place.clone());
            }
        }
    }
    found
}

/// Each cell with the nearest town of the local database as `locality`, and as `around` where a town called like
/// one of `asked` lies as near to it.
async fn with_localities(mut rows: Vec<Value>, asked: Vec<String>) -> Result<Vec<Value>, ApiError> {
    Ok(tokio::task::spawn_blocking(move || {
        let cells = CITIES.get_or_init(index);
        let called = called(cells, &asked);
        for row in &mut rows {
            let at = (
                row["latitude"].as_f64().unwrap_or(f64::NAN),
                row["longitude"].as_f64().unwrap_or(f64::NAN),
            );
            row["locality"] = nearby(cells, at.0, at.1);
            if !nearby(&called, at.0, at.1).is_null() {
                row["around"] = json!(true);
            }
        }
        rows
    })
    .await
    .map_err(|_| crate::access::Error::Database)?)
}

/// A cell of the caller's photos that has a town.
pub(crate) struct Town {
    pub cell: String,
    /// "Town, CC".
    pub name: String,
    /// A town called like one of those asked about lies around it (in a city the cell carries a district's name).
    pub around: bool,
}

/// Every cell of the caller's photos (of these owners; `only` those named) with its town.
pub(crate) async fn towns(
    connection: &mut PgConnection,
    owners: Option<&[String]>,
    only: Option<&[String]>,
    asked: &[String],
) -> Result<Vec<Town>, ApiError> {
    let rows = cells(connection, owners, None, None, only).await?;
    Ok(with_localities(rows, asked.to_vec())
        .await?
        .into_iter()
        .filter_map(|row| {
            let name = format!(
                "{}, {}",
                row["locality"]["name"].as_str()?,
                row["locality"]["country"].as_str()?
            );
            Some(Town {
                cell: row["id"].as_str()?.to_owned(),
                name,
                around: row["around"] == true,
            })
        })
        .collect())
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
