//! Deterministic, bounded household face matching and category publication under the owner's fence.
use crate::{
    access::RequestTransaction,
    api::ApiError,
    file_upload::Owner,
    photo_catalog::{CATEGORIES, ELIGIBLE, mimes},
    photo_vector,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashSet;
use uuid::Uuid;
const INVALID: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Ungültiges Analyseergebnis.",
);
fn numbers(value: &Value, length: usize) -> Result<Vec<f64>, ApiError> {
    value
        .as_array()
        .filter(|a| a.len() == length)
        .ok_or(INVALID)?
        .iter()
        .map(|v| v.as_f64().filter(|n| n.is_finite()).ok_or(INVALID))
        .collect()
}
pub(crate) async fn publish(
    tx: &mut RequestTransaction,
    source: Uuid,
    owner: &Owner,
    background: bool,
    data: &Value,
) -> Result<(), ApiError> {
    if background {
        let enabled=sqlx::query("SELECT 1 FROM photo_libraries WHERE data_owner=$1::text::lumen_data_owner AND enabled AND auto_analysis FOR SHARE").bind(owner.sql()).fetch_optional(tx.connection()).await?.is_some();
        if !enabled {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die automatische Fotoanalyse wurde für diese Bibliothek deaktiviert.",
            ));
        }
    }
    let sql = format!(
        "SELECT f.id FROM files f WHERE f.id=$2 AND f.data_owner=$3::text::lumen_data_owner AND {ELIGIBLE} FOR UPDATE"
    );
    sqlx::query(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(source)
        .bind(owner.sql())
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Dieses Foto wurde während der Analyse ersetzt oder entfernt.",
        ))?;
    // Search features are derived from the preview. Filling one must never
    // replace a correction or invalidate its revision, or notify every client.
    if let Some(words) = data.get("words") {
        let text = words
            .as_str()
            .filter(|s| s.chars().count() <= 20_000)
            .ok_or(INVALID)?;
        sqlx::query("UPDATE photo_analysis SET words=$2 WHERE file_id=$1 AND vector IS NOT NULL AND words IS NULL RETURNING file_id")
            .bind(source).bind(text).fetch_optional(tx.connection()).await?.ok_or(INVALID)?;
        return Ok(());
    }
    let vector = photo_vector::image(&data["vector"]).ok_or(INVALID)?;
    let packed = photo_vector::pack(&vector);
    if data.get("faces").is_none() {
        sqlx::query("UPDATE photo_analysis SET vector=$2,vector_model=$3 WHERE file_id=$1 AND vector IS NULL RETURNING file_id")
            .bind(source).bind(packed).bind(photo_vector::MODEL)
            .fetch_optional(tx.connection()).await?.ok_or(INVALID)?;
        return Ok(());
    }
    let faces = data["faces"]
        .as_array()
        .filter(|v| v.len() <= 100)
        .ok_or(INVALID)?;
    let categories = data["categories"]
        .as_array()
        .filter(|v| v.len() <= 10)
        .ok_or(INVALID)?;
    let mut keys = HashSet::new();
    for category in categories {
        let name = category["category"]
            .as_str()
            .filter(|v| CATEGORIES.contains(v))
            .ok_or(INVALID)?;
        category["confidence"]
            .as_f64()
            .filter(|v| (0.0..=1.0).contains(v))
            .ok_or(INVALID)?;
        if !keys.insert(name) {
            return Err(INVALID);
        }
    }
    let faces = faces
        .iter()
        .map(|face| {
            let box_ = numbers(&face["box"], 4)?;
            let embedding = numbers(&face["embedding"], 128)?;
            if box_[0] < 0.0
                || box_[1] < 0.0
                || box_[2] <= 0.0
                || box_[3] <= 0.0
                || box_[0] + box_[2] > 1.001
                || box_[1] + box_[3] > 1.001
            {
                return Err(INVALID);
            }
            Ok((box_, embedding))
        })
        .collect::<Result<Vec<_>, ApiError>>()?;
    // At face i, at most i people have been used. Keep only the i+1 closest distinct people,
    // ordered by squared distance and then face ID, independent of the order of the scan.
    let mut matches = vec![Vec::new(); faces.len()];
    if !faces.is_empty() {
        tx.visit_photo_faces(owner, |id, person, stored| {
            for (i, ((_, embedding), best)) in faces.iter().zip(&mut matches).enumerate() {
                let distance = embedding
                    .iter()
                    .zip(stored)
                    .map(|(a, b)| (a - f64::from(*b)).powi(2))
                    .sum::<f64>();
                if distance < 0.25 {
                    let hit = (distance, id, person);
                    let at = best.partition_point(|old| *old < hit);
                    if at <= i && !best[..at].iter().any(|&(_, _, p)| p == person) {
                        best.retain(|&(_, _, p)| p != person);
                        best.insert(at, hit);
                        best.truncate(i + 1);
                    }
                }
            }
        })
        .await?;
    }
    let mut used = HashSet::new();
    let mut people = Vec::new();
    let mut new_faces = Vec::new();
    for ((box_, embedding), best) in faces.into_iter().zip(matches) {
        let person = best
            .into_iter()
            .map(|(_, _, p)| p)
            .find(|p| !used.contains(p))
            .unwrap_or_else(|| {
                let id = Uuid::new_v4();
                people.push(id);
                id
            });
        used.insert(person);
        new_faces
            .push(json!({"id":Uuid::new_v4(),"person":person,"box":box_,"embedding":embedding}));
    }
    sqlx::query("INSERT INTO photo_people(id,data_owner) SELECT unnest($1::uuid[]),$2::text::lumen_data_owner").bind(&people).bind(owner.sql()).execute(tx.connection()).await?;
    sqlx::query("INSERT INTO photo_faces(id,data_owner,file_id,person_id,box,embedding) SELECT x.id,$1::text::lumen_data_owner,$2,x.person,x.box,x.embedding FROM jsonb_to_recordset($3::jsonb) AS x(id uuid,person uuid,box real[],embedding real[])").bind(owner.sql()).bind(source).bind(SqlJson(new_faces)).execute(tx.connection()).await?;
    sqlx::query("UPDATE photo_people SET revision=revision+1 WHERE id=ANY($1)")
        .bind(used.into_iter().collect::<Vec<_>>())
        .execute(tx.connection())
        .await?;
    sqlx::query("INSERT INTO photo_analysis(file_id,data_owner,model,categories,vector,vector_model) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6)").bind(source).bind(owner.sql()).bind(crate::photo_catalog::ANALYSIS_MODEL).bind(SqlJson(categories)).bind(packed).bind(photo_vector::MODEL).execute(tx.connection()).await?;
    crate::drive_edit::event(tx, owner, "photos.changed", json!({"id":source})).await
}
