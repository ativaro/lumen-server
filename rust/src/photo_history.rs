//! Import manifests and edit history expose bounded pages under the same source-file visibility.
use crate::{
    access::{Database, Error, Scope},
    api::{ApiError, invalid},
    drive::public_row,
    file_read,
    photo_catalog::{ELIGIBLE, LISTED, mimes, original},
    photo_import_job::PHOTO,
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use uuid::Uuid;

const TRUNCATED: &str = "Die Datei ist möglicherweise unvollständig.";

/// How many missing files a report lists by name.
const NAMED: usize = 20;

/// Whether a delivery `i` still waits for something: a part to read, a file half sent (`$2`), a run that did not end
/// or parts that were never sent. The history opens such a delivery by itself; only it has reservations to discard.
const OPEN: &str = "i.parts IS NOT NULL AND NOT i.abandoned AND (
    EXISTS(SELECT FROM photo_import_parts WHERE import_id=i.id AND NOT processed)
    OR i.id::text=ANY($2)
    OR coalesce((SELECT t.state<>'completed' OR t.id IS DISTINCT FROM i.partial_task AND lumen_import_short(i.id)>0
        FROM tasks t WHERE t.photo_import_id=i.id ORDER BY t.created DESC,t.id DESC LIMIT 1),true))";

/// The numbered ZIP files that the names of a delivery leave out: `…-001.zip` and `…-003.zip` miss `…-002.zip`.
/// Names that show no gap do not prove that nothing is missing, and a single number is no series.
fn gaps(names: &[String]) -> Vec<String> {
    let mut series: BTreeMap<&str, BTreeSet<u16>> = BTreeMap::new();
    for name in names {
        // One selection names a file with its folder, another without.
        let name = name.rsplit('/').next().unwrap_or(name);
        let Some(cut) = name.len().checked_sub(4) else {
            continue;
        };
        let Some((stem, ext)) = name.split_at_checked(cut) else {
            continue;
        };
        // A second download of the same file is named "… (1).zip".
        let stem = stem
            .rsplit_once(" (")
            .filter(|(_, copy)| copy.ends_with(')'))
            .map_or(stem, |v| v.0);
        if ext.eq_ignore_ascii_case(".zip")
            && let Some((prefix, number)) = stem.rsplit_once('-')
            && number.len() == 3
            && number.bytes().all(|c| c.is_ascii_digit())
            && let Ok(number) = number.parse()
        {
            series.entry(prefix).or_default().insert(number);
        }
    }
    series
        .into_iter()
        .filter(|(_, there)| there.len() > 1)
        .flat_map(|(prefix, there)| {
            (1..there.last().copied().unwrap_or(0))
                .filter(move |n| !there.contains(n))
                .map(move |n| format!("{prefix}-{n:03}.zip"))
        })
        .collect()
}

fn receiving(unfinished: &[(String, String)]) -> Vec<String> {
    unfinished.iter().map(|v| v.0.clone()).collect()
}

pub async fn imports(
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
    let Some(identity) = uri.path().strip_prefix("/api/photos/imports/") else {
        let before = params
            .get("before")
            .map(|v| v.parse::<Uuid>())
            .transpose()
            .map_err(|_| invalid())?;
        let receiving = receiving(&tx.imports_receiving().await?);
        let sql = format!(
            "SELECT jsonb_build_object('id',id,'source_path',source_path,'created',created,'parts',parts,'open',{OPEN})
            FROM photo_imports i WHERE ($1::uuid IS NULL OR (created,id)<(SELECT created,id FROM photo_imports WHERE id=$1))
            ORDER BY created DESC,id DESC LIMIT 50"
        );
        let rows = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
            .bind(before)
            .bind(receiving)
            .fetch_all(tx.connection())
            .await?
            .into_iter()
            .map(public_row)
            .collect::<Vec<_>>();
        return Ok(Json(json!(rows)));
    };
    let id = Uuid::parse_str(identity).map_err(|_| invalid())?;
    let problems = params.get("problems").is_some_and(|v| v == "true");
    let after = params
        .get("after")
        .map_or(Ok(-1), |v| v.parse::<i64>())
        .map_err(|_| invalid())?;
    if after < -1 {
        return Err(invalid());
    }
    let row=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(i)-'resume'||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM photo_imports i WHERE id=$1")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Import nicht gefunden."))?;
    let mut result = file_read::public(row.0);
    let summary=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('state',state,'count',count(*),'bytes',coalesce(sum(size),0)) FROM photo_import_items WHERE import_id=$1 GROUP BY state")
        .bind(id).fetch_all(tx.connection()).await?.into_iter().map(|v|v.0).collect::<Vec<_>>();
    let mut items=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object(
        'position',i.position,'path',i.path,'size',i.size,'mime',i.mime,'state',i.state,
        'error',i.error,'notice',concat_ws(' ',nullif(i.notice,''),CASE WHEN i.role='media' AND ph.metadata->>'truncated'='true' THEN $4 END),
        'camera',i.stamp->>'camera','export',i.stamp->>'export','file_id',CASE WHEN i.role IS DISTINCT FROM 'note' THEN i.file_id END,'sha256',i.sha256,
        'part_name',p.name,'target_name',f.name)
        FROM photo_import_items i LEFT JOIN photo_import_parts p ON p.id=i.part LEFT JOIN files f ON f.id=i.file_id LEFT JOIN photos ph ON ph.file_id=i.file_id
        WHERE i.import_id=$1 AND i.position>$2 AND (NOT $3 OR i.error<>'' OR i.notice<>'' OR i.state IN ('skipped','failed') OR ph.metadata->>'truncated'='true' AND i.role='media')
        ORDER BY i.position LIMIT 101")
        .bind(id).bind(after).bind(problems).bind(TRUNCATED).fetch_all(tx.connection()).await?.into_iter().map(|v|v.0).collect::<Vec<_>>();
    let next = if items.len() > 100 {
        items.truncate(100);
        items.last().map(|v| v["position"].clone())
    } else {
        None
    };
    let task=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('id',id,'state',state,'error',error) FROM tasks WHERE photo_import_id=$1 ORDER BY created DESC,id DESC LIMIT 1")
        .bind(id).fetch_optional(tx.connection()).await?.map_or(Value::Null,|v|v.0);
    // The shared eligibility fragment is compiled; IDs and MIME values remain parameters.
    let sql = format!(
        "SELECT count(DISTINCT i.file_id) FROM photo_import_items i JOIN files f ON f.id=i.file_id LEFT JOIN photos p ON p.file_id=f.id WHERE i.import_id=$2 AND {LISTED} AND p.thumbnail_id IS NULL"
    );
    let pending: i64 = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    result["storage_name"] = json!(tx.photo_import_storage_name(id).await?);
    if !result["parts"].is_null() {
        // A damaged part has not arrived; once a part that begins with its bytes came whole, it is no longer reported.
        let (received,unread,SqlJson(errors),mut names,missing):(i64,i64,SqlJson<Value>,Vec<String>,i64)=sqlx::query_as(
            "SELECT count(DISTINCT CASE WHEN lower(name) LIKE '%.zip' THEN coalesce(listing,sha256) ELSE id::text END) FILTER(WHERE error=''),
            count(*) FILTER(WHERE NOT processed),
            coalesce(jsonb_agg(jsonb_build_object('name',name,'error',error) ORDER BY created,id) FILTER(WHERE error<>'' AND NOT replaced),'[]'),
            coalesce(array_agg(name),'{}'),
            lumen_import_short($1)
            FROM photo_import_parts WHERE import_id=$1").bind(id).fetch_one(tx.connection()).await?;
        let (chosen, unarrived): (Vec<String>, Vec<String>) = sqlx::query_as(
            "SELECT coalesce((SELECT array_agg(path) FROM photo_import_chosen WHERE import_id=$1 AND lower(path) LIKE '%.zip'),'{}'),
            coalesce((SELECT array_agg(path) FROM lumen_import_unarrived($1)),'{}')",
        )
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
        // A part that came with damaged entries is here, but not whole: the export must not be deleted on the strength of it.
        let sql = format!(
            "SELECT jsonb_build_object(
            'imported',count(*) FILTER(WHERE {PHOTO} AND state='imported'),
            'duplicate',count(*) FILTER(WHERE {PHOTO} AND state='duplicate'),
            'not_imported',count(*) FILTER(WHERE {PHOTO} AND state IN ('skipped','failed')),
            'open',count(*) FILTER(WHERE {PHOTO} AND state='pending'),
            'total',count(*) FILTER(WHERE {PHOTO}),
            'incomplete',count(DISTINCT i.file_id) FILTER(WHERE role='media' AND state IN ('imported','duplicate') AND ph.metadata->>'truncated'='true'),
            'other',count(*) FILTER(WHERE NOT coalesce({PHOTO},false)),
            'other_unused',count(*) FILTER(WHERE NOT coalesce({PHOTO},false) AND state NOT IN ('imported','duplicate'))),
            count(DISTINCT part) FILTER(WHERE state='failed' AND error=$2),
            count(*) FILTER(WHERE state='pending' AND error=$3),
            count(*) FILTER(WHERE state='pending' AND error<>'' AND role='media'),
            count(*) FILTER(WHERE state='pending' AND error=''),
            count(*) FILTER(WHERE state='skipped' AND error=$4),
            coalesce(array_agg(DISTINCT part_name) FILTER(WHERE state='failed' AND error=$2),'{{}}')
            FROM photo_import_items i LEFT JOIN photos ph ON ph.file_id=i.file_id
            LEFT JOIN (SELECT id,name AS part_name FROM photo_import_parts) p ON p.id=i.part WHERE import_id=$1"
        );
        type Told = (SqlJson<Value>, i64, i64, i64, i64, i64, Vec<String>);
        let (SqlJson(counts), damaged, orphans, held, waiting, nested, damaged_names): Told =
            sqlx::query_as(sqlx::AssertSqlSafe(sql))
                .bind(id)
                .bind(crate::photo_import_job::CORRUPT)
                .bind(crate::photo_import_job::ORPHAN)
                .bind(crate::photo_import_job::NESTED)
                .fetch_one(tx.connection())
                .await?;
        let unfinished = tx.imports_receiving().await?;
        let sql = format!("SELECT {OPEN} FROM photo_imports i WHERE id=$1");
        let open: bool = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
            .bind(id)
            .bind(receiving(&unfinished))
            .fetch_one(tx.connection())
            .await?;
        // What was chosen or half sent and is not here; a damaged part is told with the errors.
        let unsent: BTreeSet<&str> = unarrived
            .iter()
            .chain(unfinished.iter().filter(|v| v.0 == identity).map(|v| &v.1))
            .map(String::as_str)
            .filter(|name| {
                !errors
                    .as_array()
                    .is_some_and(|all| all.iter().any(|e| e["name"] == *name))
            })
            .collect();
        let parts = received + missing;
        names.extend(chosen);
        let gaps = gaps(&names);
        let unreadable = errors.as_array().map_or(0, Vec::len);
        let live = result["abandoned"] != true;
        // Only what would change something is offered.
        result["resumable"] = json!(
            live && (unread > 0
                || received > 0 && (task["state"] != "completed" || missing == 0 && held > 0)
                || pending > 0)
        );
        result["finishable"] = json!(live && missing > 0 && received > 0 && waiting + held > 0);
        result["discardable"] = json!(open || live && held > 0);
        result["complete"] = json!(
            unread == 0
                && missing == 0
                && unsent.is_empty()
                && gaps.is_empty()
                && unreadable == 0
                && damaged == 0
                && live
        );
        result["parts"] = json!(parts);
        result["received"] = json!(received);
        result["missing"] = json!(missing);
        result["gaps"] = json!(gaps);
        // A folder may hold a great many: the page is told how many, and the first of them by name.
        result["unsent"] = json!(unsent.iter().take(NAMED).collect::<Vec<_>>());
        result["unsent_count"] = json!(unsent.len());
        result["damaged"] = json!(damaged);
        result["damaged_names"] = json!(damaged_names);
        result["orphans"] = json!(orphans);
        result["nested"] = json!(nested);
        result["part_errors"] = errors;
        result["unreadable"] = json!(unreadable);
        result["counts"] = counts;
    }
    result["summary"] = json!(summary);
    result["items"] = json!(items);
    result["next_cursor"] = json!(next);
    result["previews_pending"] = json!(pending);
    result["task"] = task;
    Ok(Json(result))
}

pub async fn variants(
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
    let id = uri
        .path()
        .strip_prefix("/api/photos/")
        .and_then(|s| s.strip_suffix("/variants"))
        .and_then(|s| Uuid::parse_str(s).ok())
        .ok_or_else(invalid)?;
    original(&mut tx, id).await?;
    let sql = format!(
        "WITH RECURSIVE descendants(id,depth) AS (SELECT $2::uuid,0 UNION ALL SELECT v.file_id,d.depth+1 FROM photo_variants v JOIN descendants d ON v.source_id=d.id JOIN files source ON source.id=$2 WHERE v.data_owner=source.data_owner AND d.depth<16) SELECT jsonb_build_object('file_id',v.file_id,'source_id',v.source_id,'task_id',v.task_id,'recipe',v.recipe,'created',v.created,'name',f.name,'current',f.current,'trashed',f.trashed) FROM photo_variants v JOIN descendants d ON d.id=v.file_id JOIN files f ON f.id=v.file_id JOIN files source ON source.id=$2 WHERE v.data_owner=source.data_owner AND {LISTED} ORDER BY v.created DESC LIMIT 100"
    );
    let rows = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(id)
        .fetch_all(tx.connection())
        .await?
        .into_iter()
        .map(public_row)
        .collect::<Vec<_>>();
    Ok(Json(json!(rows)))
}

pub async fn latest_text(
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
    let id = uri
        .path()
        .strip_prefix("/api/photos/")
        .and_then(|s| s.strip_suffix("/text"))
        .and_then(|s| Uuid::parse_str(s).ok())
        .ok_or_else(invalid)?;
    original(&mut tx, id).await?;
    let sql = format!(
        "SELECT to_jsonb(t) FROM tasks t JOIN files f ON f.id=t.media_file AND f.data_owner=t.data_owner WHERE t.media_file=$2 AND t.kind='photo_ocr' AND {ELIGIBLE} ORDER BY t.created DESC LIMIT 1"
    );
    let mut row = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .map_or(Value::Null, |v| file_read::public(v.0));
    if let Some(fields) = row.as_object_mut() {
        fields.remove("photo_background");
    }
    Ok(Json(row))
}

pub async fn text_capabilities(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let languages = crate::text_languages::of_person(&mut tx).await?;
    let ready = crate::photo_catalog::ocr_ready();
    Ok(Json(
        json!({"ready":ready,"languages":languages.as_str().split('+').collect::<Vec<_>>()}),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numbered_zip_files_show_a_gap_and_other_names_do_not() {
        let names = |list: &[&str]| list.iter().map(|v| v.to_string()).collect::<Vec<_>>();
        assert_eq!(
            gaps(&names(&["takeout-1-002.zip", "takeout-1-004 (1).zip"])),
            ["takeout-1-001.zip", "takeout-1-003.zip"]
        );
        for whole in [
            &["a-001.zip", "a-002.zip"][..],
            &["IMG-001.jpg", "IMG-003.jpg"],
            &["photos-2024.zip", "photos-2026.zip", "ü.z", "zip"],
            &["DCIM-101.zip"],
        ] {
            assert!(gaps(&names(whole)).is_empty(), "{whole:?}");
        }
    }
}
