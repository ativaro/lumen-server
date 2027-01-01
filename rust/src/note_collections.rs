//! Collection CAS uses the same per-owner locks as the existing paired Notes writer.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::Row;
use std::collections::{BTreeMap, BTreeSet};

const DENIED: &str = "Dieser Bereich ist nicht freigegeben.";

#[derive(Deserialize)]
struct Change {
    collection: String,
}

pub(crate) async fn edit(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let uri = request.uri().clone();
    let (headers, value, _slot) = crate::notes::browser_input(&db, request).await?;
    for key in ["ai_allowed", "ai_override"] {
        if value.get(key).is_some_and(|v| !v.is_null()) {
            crate::drive_edit::boolean(&value, key, None)?;
        }
    }
    let target = if method == Method::PATCH {
        let value = value["target"]
            .as_str()
            .filter(|v| valid_name(v))
            .ok_or_else(invalid)?;
        Some(value.to_owned())
    } else {
        None
    };
    let body: Change = serde_json::from_value(value).map_err(|_| invalid())?;
    if !valid_name(&body.collection) {
        return Err(invalid());
    }
    let Query(params) = Query::<std::collections::HashMap<String, String>>::try_from_uri(&uri)
        .map_err(|_| invalid())?;
    let document = params
        .get("document_id")
        .filter(|_| method != Method::POST)
        .map(|v| uuid::Uuid::parse_str(v))
        .transpose()
        .map_err(|_| invalid())?;
    let mut tx = db.begin(&headers, &method, Scope::Area("notes")).await?;
    let owner = if method == Method::POST {
        Owner(tx.session.id, None)
    } else if let Some(id) = document {
        let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,collection FROM documents WHERE id=$1 AND kind='note' AND NOT deleted")
            .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Eintrag nicht gefunden."))?;
        let name: String = row.try_get("collection")?;
        if name != body.collection && !name.starts_with(&(body.collection.clone() + "/")) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Notiz gehört nicht zu dieser Sammlung.",
            ));
        }
        Owner::row(&row)?
    } else {
        let rows=sqlx::query(r#"SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM (
            SELECT data_owner FROM note_collections WHERE name=$1
            UNION SELECT data_owner FROM documents WHERE kind='note' AND NOT deleted AND (collection=$1 OR starts_with(collection,$1||'/'))
            UNION SELECT data_owner FROM knowledge_permissions WHERE collection=$1 AND allowed IS NOT NULL) owners"#)
            .bind(&body.collection).fetch_all(tx.connection()).await?;
        if rows.len() != 1 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte zuerst eine Notiz dieser Sammlung auswählen; die Zuordnung ist nicht eindeutig.",
            ));
        }
        Owner::row(&rows[0])?
    };
    if method == Method::PATCH {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("memory-sync:{}", owner.key()))
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("collections:{}", owner.key()))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, DENIED))?;
    let result = if method == Method::POST {
        sqlx::query("INSERT INTO note_collections(data_owner,name) VALUES($1::text::lumen_data_owner,$2) ON CONFLICT DO NOTHING").bind(owner.sql()).bind(&body.collection).execute(tx.connection()).await?;
        json!({"name":body.collection})
    } else if method == Method::DELETE {
        let permission:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM knowledge_permissions WHERE data_owner=$1::text::lumen_data_owner AND collection=$2 AND allowed IS NOT NULL)").bind(owner.sql()).bind(&body.collection).fetch_one(tx.connection()).await?;
        if permission {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Vor dem Entfernen die Sammlungsfreigabe aufheben.",
            ));
        }
        let occupied:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE data_owner=$1::text::lumen_data_owner AND collection=$2 AND kind='note' AND NOT deleted)").bind(owner.sql()).bind(&body.collection).fetch_one(tx.connection()).await?;
        if occupied {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte die Notizen zuerst in eine andere Sammlung verschieben.",
            ));
        }
        sqlx::query(
            "DELETE FROM note_collections WHERE data_owner=$1::text::lumen_data_owner AND name=$2",
        )
        .bind(owner.sql())
        .bind(&body.collection)
        .execute(tx.connection())
        .await?;
        json!({"ok":true})
    } else {
        let target = target.as_deref().ok_or_else(invalid)?;
        if target == body.collection {
            tx.commit().await?;
            return Ok(Json(json!({"name":target})));
        }
        if target.starts_with(&(body.collection.clone() + "/")) {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Eine Sammlung kann nicht in sich selbst verschoben werden.",
            ));
        }
        let permission:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM knowledge_permissions WHERE data_owner=$1::text::lumen_data_owner AND allowed IS NOT NULL AND (collection=$2 OR starts_with(collection,$2||'/')))").bind(owner.sql()).bind(&body.collection).fetch_one(tx.connection()).await?;
        if permission {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Vor dem Umbenennen die Sammlungsfreigabe entfernen.",
            ));
        }
        let known:Vec<String>=sqlx::query_scalar("SELECT name FROM note_collections WHERE data_owner=$1::text::lumen_data_owner UNION SELECT collection FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='note' AND NOT deleted").bind(owner.sql()).fetch_all(tx.connection()).await?;
        let prefix = format!("{}/", body.collection);
        let target_prefix = format!("{target}/");
        let moved: BTreeSet<_> = known
            .iter()
            .filter(|v| *v == &body.collection || v.starts_with(&prefix))
            .cloned()
            .collect();
        if moved.is_empty() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Sammlung wurde inzwischen geändert. Bitte neu laden.",
            ));
        }
        if known
            .iter()
            .any(|v| !moved.contains(v) && (v == target || v.starts_with(&target_prefix)))
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Zielsammlung existiert bereits.",
            ));
        }
        let renamed: Vec<_> = moved
            .iter()
            .map(|v| format!("{target}{}", &v[body.collection.len()..]))
            .collect();
        if renamed.iter().any(|v| !valid_name(v)) {
            return Err(invalid());
        }
        let rows=sqlx::query("SELECT id,note_path FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='note' AND NOT deleted AND (collection=$2 OR starts_with(collection,$2||'/')) FOR UPDATE").bind(owner.sql()).bind(&body.collection).fetch_all(tx.connection()).await?;
        let mut ids = Vec::with_capacity(rows.len());
        for row in rows {
            let path: String = row.try_get("note_path")?;
            if !crate::notes::valid_path(&format!("{target}{}", &path[body.collection.len()..])) {
                return Err(invalid());
            }
            ids.push(row.try_get::<uuid::Uuid, _>("id")?);
        }
        sqlx::query("UPDATE documents SET note_path=$1||substr(note_path,char_length($2)+1),revision=revision+1,updated=now() WHERE id=ANY($3) AND data_owner=$4::text::lumen_data_owner")
            .bind(target).bind(&body.collection).bind(ids).bind(owner.sql()).execute(tx.connection()).await?;
        sqlx::query("DELETE FROM note_collections WHERE data_owner=$1::text::lumen_data_owner AND name=ANY($2)").bind(owner.sql()).bind(moved.into_iter().collect::<Vec<_>>()).execute(tx.connection()).await?;
        sqlx::query("INSERT INTO note_collections(data_owner,name) SELECT $1::text::lumen_data_owner,name FROM unnest($2::text[]) name ON CONFLICT DO NOTHING").bind(owner.sql()).bind(renamed).execute(tx.connection()).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(owner.key())
            .execute(tx.connection())
            .await?;
        crate::drive_edit::event(
            &mut tx,
            &owner,
            "collection.renamed",
            json!({"from":body.collection,"to":target}),
        )
        .await?;
        let data = std::path::PathBuf::from(
            std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()),
        );
        crate::memory_cache::revoke(&data).await?;
        json!({"name":target})
    };
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn browser_read(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?;
    // As the list (`documents::list`): with `tasks=app` the app's tasks are counted apart.
    let app = if uri
        .query()
        .is_some_and(|query| query.split('&').any(|v| v == "tasks=app"))
    {
        crate::infrastructure_guides::task_notes(&mut tx).await?
    } else {
        vec![]
    };
    let rows: Vec<sqlx::types::Json<Value>> = sqlx::query_scalar(r#"
        WITH c AS (
          SELECT data_owner,name FROM note_collections
          UNION SELECT data_owner,collection FROM documents WHERE kind='note' AND NOT deleted
          UNION SELECT data_owner,collection FROM knowledge_permissions WHERE allowed IS NOT NULL)
        SELECT jsonb_build_object('name',c.name,'count',count(d.id) FILTER (WHERE d.id<>ALL($1)),
          'app_tasks',count(d.id) FILTER (WHERE d.id=ANY($1)),'can_write',
          count(DISTINCT c.data_owner)=1 AND bool_and(lumen_data_role(c.data_owner) IN ('manager','editor')))
        FROM c LEFT JOIN documents d ON d.data_owner=c.data_owner AND d.collection=c.name
          AND d.kind='note' AND NOT d.deleted
        GROUP BY c.name ORDER BY c.name"#).bind(&app).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(|v| v.0).collect::<Vec<_>>()
    )))
}

pub(crate) fn valid_name(value: &str) -> bool {
    let parts: Vec<_> = value.split('/').collect();
    !value.is_empty()
        && value.chars().count() + 8 <= 512
        && !value.contains('\\')
        && !value.chars().any(|c| c < ' ')
        && parts[0] != "attachments"
        && parts
            .iter()
            .all(|p| !p.is_empty() && !p.starts_with('.') && p.trim() == *p && p.len() <= 200)
}

async fn names(tx: &mut RequestTransaction) -> Result<Vec<String>, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT DISTINCT name FROM note_collections ORDER BY name")
            .fetch_all(tx.connection())
            .await?,
    )
}

pub(crate) async fn read(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin_device(&headers, "notes").await?;
    let result = names(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(json!({"names":result})))
}

#[derive(Deserialize)]
struct Folders {
    before: Vec<String>,
    after: Vec<String>,
}

pub(crate) async fn reconcile(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    // Both 5,000-name lists fit even when every Unicode scalar uses JSON surrogate escapes.
    let (headers, value, _slot) =
        crate::notes::paired_input(&db, request, 64 * 1024 * 1024).await?;
    let folders: Folders = serde_json::from_value(value).map_err(|_| invalid())?;
    if folders.before.len() > 5000
        || folders.after.len() > 5000
        || folders
            .before
            .iter()
            .chain(&folders.after)
            .any(|v| !valid_name(v))
    {
        return Err(invalid());
    }
    let before: Vec<_> = folders
        .before
        .into_iter()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let after: Vec<_> = folders
        .after
        .into_iter()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let mut tx = db.begin_device(&headers, "notes").await?;
    let targets = sqlx::query("SELECT (d.data_owner).user_id AS owner,(d.data_owner).project_id AS project FROM (SELECT lumen_data_destinations() AS data_owner) d ORDER BY d.data_owner")
        .fetch_all(tx.connection()).await?;
    for target in targets {
        let owner = Owner::row(&target)?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("collections:{}", owner.key()))
            .execute(tx.connection())
            .await?;
    }
    let current = names(&mut tx).await?;
    if current == after || current != before {
        let applied = current == after;
        tx.commit().await?;
        return Ok(Json(json!({"applied":applied,"names":current})));
    }
    let removed: Vec<_> = current
        .iter()
        .filter(|v| after.binary_search(*v).is_err())
        .cloned()
        .collect();
    let rows = sqlx::query("SELECT name,(data_owner).user_id AS owner,(data_owner).project_id AS project FROM note_collections WHERE name=ANY($1) ORDER BY name,data_owner")
        .bind(&removed).fetch_all(tx.connection()).await?;
    let mut planned = BTreeMap::new();
    for row in rows {
        let name: String = row.try_get("name")?;
        if planned.insert(name, Owner::row(&row)?).is_some() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Mehrere bestehende Sammlungen tragen diesen Namen. Bitte einzeln in Lumen Notes prüfen.",
            ));
        }
    }
    if planned.len() != removed.len() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Mehrere bestehende Sammlungen tragen diesen Namen. Bitte einzeln in Lumen Notes prüfen.",
        ));
    }
    let owners: BTreeMap<_, _> = planned.values().map(|v| (v.key(), v)).collect();
    for owner in owners.values() {
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, DENIED))?;
    }
    let occupied: bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents d JOIN note_collections c ON c.data_owner=d.data_owner WHERE c.name=ANY($1) AND d.kind='note' AND NOT d.deleted AND (d.collection=c.name OR starts_with(d.collection,c.name||'/')))")
        .bind(&removed).fetch_one(tx.connection()).await?;
    if occupied {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Sammlung enthält noch Notizen. Erneut abgleichen.",
        ));
    }
    let old_names: Vec<_> = planned.keys().cloned().collect();
    let old_owners: Vec<_> = planned.values().map(|v| v.sql()).collect();
    sqlx::query("DELETE FROM note_collections c USING unnest($1::text[],$2::text[]) p(name,owner) WHERE c.name=p.name AND c.data_owner=p.owner::lumen_data_owner")
        .bind(old_names).bind(old_owners).execute(tx.connection()).await?;
    let added: Vec<_> = after
        .iter()
        .filter(|v| current.binary_search(*v).is_err())
        .cloned()
        .collect();
    if !added.is_empty() {
        let owner = Owner(tx.session.id, None);
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, DENIED))?;
        sqlx::query("INSERT INTO note_collections(data_owner,name) SELECT $1::text::lumen_data_owner,name FROM unnest($2::text[]) name ON CONFLICT DO NOTHING")
            .bind(owner.sql()).bind(added).execute(tx.connection()).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"applied":true,"names":after})))
}
