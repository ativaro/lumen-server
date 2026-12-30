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
/// One-degree GeoNames buckets within reach of a point, or of any point in
/// the tenth-degree cell starting at (latitude, longitude). Keep both poles
/// and the date line in the same calculation for filtering and resolution.
const RADIUS_KM: f64 = 25.0;
fn buckets(latitude: f64, longitude: f64, width: f64) -> impl Iterator<Item = (i32, i32)> {
    let longitude = (longitude + 180.).rem_euclid(360.) - 180.;
    let angle = RADIUS_KM / 6371.;
    let delta_lat = angle.to_degrees();
    let extreme = latitude.abs().max((latitude + width).abs());
    let delta_lon = if extreme + delta_lat >= 90. {
        180.
    } else {
        (angle.sin() / extreme.to_radians().cos())
            .asin()
            .to_degrees()
    };
    let west = (longitude - delta_lon).floor() as i32;
    let east = (longitude + width + delta_lon).floor() as i32;
    let south = ((latitude - delta_lat).floor() as i32).max(-90);
    let north = ((latitude + width + delta_lat).floor() as i32).min(90);
    (south..=north).flat_map(move |lat| {
        (west..=east.min(west + 359)).map(move |lon| (lat, (lon + 180).rem_euclid(360) - 180))
    })
}

fn distance_km(latitude: f64, longitude: f64, lat: f64, lon: f64) -> f64 {
    let h = ((lat - latitude).to_radians() / 2.0).sin().powi(2)
        + latitude.to_radians().cos()
            * lat.to_radians().cos()
            * ((lon - longitude).to_radians() / 2.0).sin().powi(2);
    12742.0 * h.clamp(0.0, 1.0).sqrt().asin()
}

fn nearby(cells: &Cells, latitude: f64, longitude: f64) -> Value {
    if !latitude.is_finite()
        || !longitude.is_finite()
        || !(-90.0..=90.0).contains(&latitude)
        || !(-180.0..=180.0).contains(&longitude)
    {
        return Value::Null;
    }
    let mut best = Value::Null;
    let mut distance = RADIUS_KM;
    for bucket in buckets(latitude, longitude, 0.) {
        for (id, name, country, lat, lon) in cells.get(&bucket).into_iter().flatten() {
            let km = distance_km(latitude, longitude, *lat, *lon);
            if km < distance {
                distance = km;
                best = json!({"id":id,"name":name,"country":country,"distance_km":(km*10.0).round_ties_even()/10.0,"source":"GeoNames"});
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
    let mut rows = cells(tx.connection(), after.map(String::as_str)).await?;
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

async fn cells(connection: &mut PgConnection, after: Option<&str>) -> Result<Vec<Value>, ApiError> {
    let sql = format!(
        "WITH located AS (SELECT f.id,coalesce(f.taken,f.created AT TIME ZONE 'UTC') AS moment,p.thumbnail_id IS NOT NULL AS shown,p.metadata,p.cell AS place FROM files f JOIN photos p ON p.file_id=f.id WHERE {LISTED}) SELECT jsonb_build_object('id',place,'count',count(*),'latitude',avg((metadata->>'latitude')::float),'longitude',avg((metadata->>'longitude')::float),'cover_id',(array_agg(id ORDER BY shown DESC,moment DESC,id DESC))[1]) FROM located WHERE place IS NOT NULL AND ($2::text IS NULL OR place>$2) GROUP BY place ORDER BY place LIMIT 101"
    );
    Ok(
        sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
            .bind(mimes())
            .bind(after)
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

/// A place name can match a whole word of the request or be mentioned in
/// full. Only buckets sharing a word can do either. This is a necessary
/// condition, never the decision about which town a photo belongs to.
async fn possible_cells(
    connection: &mut PgConnection,
    owners: Option<&[String]>,
    text: &str,
    country: bool,
    full_name: bool,
) -> Result<Vec<String>, ApiError> {
    let mut keys: Vec<String> = sqlx::query_scalar(include_str!("photo_cells.sql"))
        .bind(owners)
        .fetch_all(connection)
        .await?;
    if keys.is_empty() {
        return Ok(keys);
    }
    let text = text.to_lowercase();
    tokio::task::spawn_blocking(move || {
        let words: std::collections::HashSet<_> = text
            .split(|c: char| !c.is_alphanumeric())
            .filter(|w| !w.is_empty())
            .collect();
        let cities = CITIES.get_or_init(index);
        let mut possible = HashMap::new();
        keys.retain(|key| {
            let Some((a, b)) = key.split_once(':') else {
                return true;
            };
            let (Ok(a), Ok(b)) = (a.parse::<f64>(), b.parse::<f64>()) else {
                return true;
            };
            // A point in this cell is at most half a diagonal from
            // its centre (longitude contracts away from the equator).
            let margin = 6371. * (0.05_f64.to_radians() * 2_f64.sqrt());
            let center = (a / 10. + 0.05, b / 10. + 0.05);
            buckets(a / 10., b / 10., 0.1).any(|bucket| {
                let matches = possible.entry(bucket).or_insert_with(|| {
                    cities
                        .get(&bucket)
                        .into_iter()
                        .flatten()
                        .filter(|(_, name, code, _, _)| {
                            country && words.contains(code.to_lowercase().as_str())
                                || (name
                                    .to_lowercase()
                                    .split(|c: char| !c.is_alphanumeric())
                                    .any(|w| words.contains(w))
                                    && (!full_name || crate::drive::named(&text, name)))
                        })
                        .map(|p| (p.3, p.4))
                        .collect::<Vec<_>>()
                });
                matches.iter().any(|&(lat, lon)| {
                    distance_km(center.0, center.1, lat, lon) <= RADIUS_KM + margin
                })
            })
        });
        keys
    })
    .await
    .map_err(|_| crate::access::Error::Database.into())
}

pub(crate) enum Lookup<'a> {
    Cells(&'a [String]),
    Named(&'a [String]),
    Search { text: &'a str, literal: bool },
}

/// Keep explicit place filters, labels for returned hits and search words distinct.
pub(crate) async fn towns(
    connection: &mut PgConnection,
    owners: Option<&[String]>,
    lookup: Lookup<'_>,
) -> Result<Vec<Town>, ApiError> {
    let candidates;
    let mut asked: &[String] = &[];
    let selected = match lookup {
        Lookup::Cells(only) => only,
        Lookup::Named(names) => {
            asked = names;
            candidates = possible_cells(connection, owners, &names.join(" "), true, false).await?;
            &candidates
        }
        Lookup::Search { text, literal } => {
            candidates = possible_cells(connection, owners, text, false, !literal).await?;
            &candidates
        }
    };
    if selected.is_empty() {
        return Ok(vec![]);
    }
    // The town is resolved at the mean of the visible coordinates, not the
    // cell centre. Cover photos, sorting and counts belong only to the map.
    let sql=format!("SELECT jsonb_build_object('id',p.cell,'latitude',avg((p.metadata->>'latitude')::float),'longitude',avg((p.metadata->>'longitude')::float))
        FROM photos p JOIN files f ON f.id=p.file_id WHERE {LISTED} AND p.cell=ANY($2)
        AND ($3::text[] IS NULL OR p.data_owner=ANY(ARRAY(SELECT unnest($3::text[])::lumen_data_owner)))
        GROUP BY p.cell");
    let rows = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(selected)
        .bind(owners)
        .fetch_all(connection)
        .await?
        .into_iter()
        .map(|row| row.0)
        .collect();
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
