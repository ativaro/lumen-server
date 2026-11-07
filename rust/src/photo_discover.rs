//! Person and motif corrections serialize with analysis publication on the existing owner lock.
use crate::{
    access::{Database, Device, Error, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    drive::public_row,
    drive_edit,
    file_upload::{self, Owner},
    photo_albums,
    photo_catalog::{CATEGORIES, ELIGIBLE, mimes, original},
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

const PERSON: ApiError = ApiError(StatusCode::NOT_FOUND, "Person nicht gefunden.");
const TARGET: ApiError = ApiError(StatusCode::NOT_FOUND, "Zielperson nicht gefunden.");
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Person wurde inzwischen geändert. Bitte neu laden.",
);
const FACE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Zuordnung wurde inzwischen geändert. Bitte neu laden.",
);

async fn lock(tx: &mut RequestTransaction, owner: &Owner) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    file_upload::lock_project_owner(tx, owner).await?;
    let writable:bool=sqlx::query_scalar("SELECT coalesce(lumen_data_role($1::text::lumen_data_owner) IN ('manager','editor'),false)")
        .bind(owner.sql()).fetch_one(tx.connection()).await?;
    if !writable {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist nicht freigegeben.",
        ));
    }
    Ok(())
}

async fn person(tx: &mut RequestTransaction, identity: Uuid) -> Result<(Owner, i64), ApiError> {
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM photo_people WHERE id=$1")
        .bind(identity).fetch_optional(tx.connection()).await?.ok_or(PERSON)?;
    let owner = Owner::row(&row)?;
    lock(tx, &owner).await?;
    let revision: i32 =
        sqlx::query_scalar("SELECT revision FROM photo_people WHERE id=$1 FOR UPDATE")
            .bind(identity)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(PERSON)?;
    Ok((owner, i64::from(revision)))
}

pub(crate) async fn overview(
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
    let sql = include_str!("photo_overview.sql")
        .replace("{state}", crate::photo_producer::ANALYSIS_STATE)
        .replace("{history}", crate::photo_producer::HISTORY);
    let mut value = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .fetch_one(tx.connection())
        .await?
        .0;
    value["ready"] = json!(crate::photo_catalog::models_ready(false));
    value["model"] = json!("dlib-resnet-v1-clip-laion2b-v1");
    let mut states = json!({"pending":0,"queued":0,"running":0,"paused":0,"cancelled":0,"retry_waiting":0,"failed":0,"disabled":0,"read_only":0});
    states.as_object_mut().expect("constructed object").extend(
        value["analysis"]
            .as_object()
            .expect("database object")
            .clone(),
    );
    value["analysis"] = states;
    value["automatic"]["paused"] = json!(db.photo_producer_paused().await?);
    let labels = [
        "Haustiere",
        "Fahrzeuge",
        "Essen",
        "Landschaften",
        "Nacht",
        "Hochzeiten",
        "Dokumente",
        "Belege",
        "Porträts",
        "Screenshots",
    ];
    let counts = value["categories"].as_array().expect("database array");
    value["categories"]=json!(CATEGORIES.iter().zip(labels).map(|(key,label)| {
        let found=counts.iter().find(|v|v["key"]==*key);
        json!({"key":key,"label":label,"count":found.map_or(json!(0),|v|v["count"].clone()),"cover_id":found.map_or(Value::Null,|v|v["cover_id"].clone())})
    }).collect::<Vec<_>>());
    Ok(Json(value))
}

pub(crate) async fn read(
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
    if let Some(id) = uri.path().strip_prefix("/api/photos/discover/photo/") {
        let id = Uuid::parse_str(id).map_err(|_| invalid())?;
        original(&mut tx, id, db.origin()).await?;
        let analysis=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('model',model,'categories',categories,'analyzed_at',analyzed_at,'revision',revision) FROM photo_analysis WHERE file_id=$1")
            .bind(id).fetch_optional(tx.connection()).await?.map_or(Value::Null,public_row);
        let faces=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('id',x.id,'person_id',x.person_id,'box',x.box,'hidden',x.hidden,'name',p.name,'revision',p.revision) FROM photo_faces x JOIN photo_people p ON p.id=x.person_id WHERE x.file_id=$1 ORDER BY x.id")
            .bind(id).fetch_all(tx.connection()).await?.into_iter().map(|v|v.0).collect::<Vec<_>>();
        return Ok(Json(json!({"analysis":analysis,"faces":faces})));
    }
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let parse = |key: &str| {
        params
            .get(key)
            .map(|s| Uuid::parse_str(s))
            .transpose()
            .map_err(|_| invalid())
    };
    let after = parse("after")?;
    let owner = if let Some(id) = parse("merge_from")? {
        Some(person(&mut tx, id).await?.0.sql())
    } else {
        None
    };
    // Only the shared compiled eligibility expression is interpolated; filters remain bound.
    let sql = format!(
        "SELECT jsonb_build_object('id',p.id,'name',p.name,'revision',p.revision,'can_write',lumen_data_role(p.data_owner) IN ('manager','editor'),'count',count(DISTINCT f.id),'cover_id',(array_agg(f.id ORDER BY f.created DESC,f.id DESC,x.id))[1],'box',(array_agg(to_jsonb(x.box) ORDER BY f.created DESC,f.id DESC,x.id))[1]) FROM photo_people p JOIN photo_faces x ON x.person_id=p.id JOIN files f ON f.id=x.file_id WHERE NOT x.hidden AND {ELIGIBLE} AND ($2::text IS NULL OR p.data_owner=$2::text::lumen_data_owner) AND ($3::uuid IS NULL OR p.id>$3) GROUP BY p.id ORDER BY p.id LIMIT 61"
    );
    let mut rows = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(owner)
        .bind(after)
        .fetch_all(tx.connection())
        .await?
        .into_iter()
        .map(|v| v.0)
        .collect::<Vec<_>>();
    let next = if rows.len() > 60 {
        rows.truncate(60);
        rows.last().map(|v| v["id"].clone())
    } else {
        None
    };
    Ok(Json(json!({"items":rows,"next_cursor":next})))
}

pub(crate) async fn edit(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let headers = request.headers().clone();
    let method = request.method().clone();
    reject_retired_scope(&uri)?;
    let access = db.begin(&headers, &method, Scope::Area("photos")).await?;
    if matches!(access.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    access.commit().await?;
    let id = uri
        .path()
        .split('/')
        .nth(5)
        .and_then(|s| Uuid::parse_str(s).ok())
        .ok_or_else(invalid)?;
    let bytes = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    let revision = drive_edit::revision(&body)?;
    let mut tx = db.begin(&headers, &method, Scope::Area("photos")).await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let result = if uri.path().contains("/people/") {
        let (owner, current) = person(&mut tx, id).await?;
        if uri.path().ends_with("/merge") {
            let target = drive_edit::id(&body, "target")?.ok_or_else(invalid)?;
            let expected = body["target_revision"]
                .as_i64()
                .filter(|n| *n >= 1)
                .ok_or_else(invalid)?;
            if target == id {
                return Err(TARGET);
            }
            let target_revision:Option<i32>=sqlx::query_scalar("SELECT revision FROM photo_people WHERE id=$1 AND data_owner=$2::text::lumen_data_owner FOR UPDATE")
                .bind(target).bind(owner.sql()).fetch_optional(tx.connection()).await?;
            let target_revision = target_revision.ok_or(TARGET)?;
            if current != revision || i64::from(target_revision) != expected {
                return Err(CHANGED);
            }
            sqlx::query("UPDATE photo_faces SET person_id=$1 WHERE person_id=$2")
                .bind(target)
                .bind(id)
                .execute(tx.connection())
                .await?;
            sqlx::query("DELETE FROM photo_people WHERE id=$1")
                .bind(id)
                .execute(tx.connection())
                .await?;
            sqlx::query("UPDATE photo_people SET revision=revision+1 WHERE id=$1")
                .bind(target)
                .execute(tx.connection())
                .await?;
            json!({"merged":true})
        } else {
            let title = photo_albums::title(&body)?;
            if current != revision {
                return Err(CHANGED);
            }
            sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE photo_people SET name=$1,revision=revision+1 WHERE id=$2 RETURNING jsonb_build_object('id',id,'name',name,'revision',revision)")
                .bind(title).bind(id).fetch_one(tx.connection()).await?.0
        }
    } else if uri.path().contains("/faces/") {
        let previous = drive_edit::id(&body, "previous_person")?.ok_or_else(invalid)?;
        let (owner, current) = person(&mut tx, previous).await?;
        let face: Option<Uuid> = sqlx::query_scalar(
            "SELECT file_id FROM photo_faces WHERE id=$1 AND person_id=$2 FOR UPDATE",
        )
        .bind(id)
        .bind(previous)
        .fetch_optional(tx.connection())
        .await?;
        let file = face.ok_or(FACE)?;
        if current != revision {
            return Err(FACE);
        }
        original(&mut tx, file, db.origin()).await?;
        if uri.path().ends_with("/visibility") {
            let hidden = drive_edit::boolean(&body, "hidden", None)?;
            sqlx::query("UPDATE photo_faces SET hidden=$1 WHERE id=$2")
                .bind(hidden)
                .bind(id)
                .execute(tx.connection())
                .await?;
            sqlx::query("UPDATE photo_people SET revision=revision+1 WHERE id=$1")
                .bind(previous)
                .execute(tx.connection())
                .await?;
            json!({"hidden":hidden})
        } else {
            let target = if let Some(target) = drive_edit::id(&body, "person_id")? {
                let exists:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_people WHERE id=$1 AND data_owner=$2::text::lumen_data_owner)")
                    .bind(target).bind(owner.sql()).fetch_one(tx.connection()).await?;
                if !exists {
                    return Err(TARGET);
                }
                target
            } else {
                let target = Uuid::new_v4();
                sqlx::query(
                    "INSERT INTO photo_people(id,data_owner) VALUES($1,$2::text::lumen_data_owner)",
                )
                .bind(target)
                .bind(owner.sql())
                .execute(tx.connection())
                .await?;
                target
            };
            sqlx::query("UPDATE photo_faces SET person_id=$1 WHERE id=$2")
                .bind(target)
                .bind(id)
                .execute(tx.connection())
                .await?;
            sqlx::query("UPDATE photo_people SET revision=revision+1 WHERE id=ANY($1)")
                .bind(vec![target, previous])
                .execute(tx.connection())
                .await?;
            json!({"person_id":target})
        }
    } else {
        let categories = body["categories"]
            .as_array()
            .filter(|a| a.len() <= 10)
            .ok_or_else(invalid)?;
        let mut keys = HashSet::new();
        for category in categories {
            let key = category
                .as_str()
                .filter(|s| CATEGORIES.contains(s))
                .ok_or_else(invalid)?;
            if !keys.insert(key) {
                return Err(invalid());
            }
        }
        original(&mut tx, id, db.origin()).await?;
        let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM files WHERE id=$1").bind(id).fetch_one(tx.connection()).await?;
        lock(&mut tx, &Owner::row(&row)?).await?;
        original(&mut tx, id, db.origin()).await?;
        let categories = categories
            .iter()
            .map(|v| json!({"category":v,"manual":true}))
            .collect::<Vec<_>>();
        let changed=sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE photo_analysis SET categories=$1,revision=revision+1 WHERE file_id=$2 AND revision=$3 RETURNING jsonb_build_object('revision',revision)")
            .bind(SqlJson(categories)).bind(id).bind(revision).fetch_optional(tx.connection()).await?
            .ok_or(ApiError(StatusCode::CONFLICT,"Die Motive wurden inzwischen geändert. Bitte neu laden."))?;
        changed.0
    };
    tx.commit().await?;
    Ok(Json(result))
}
