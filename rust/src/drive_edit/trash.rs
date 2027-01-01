//! The preview and the final request resolve exactly the same set under the Drive writer lock. The device rule and the
//! signature are those of every bin (`purge`). Her own Drive and the Drives of the projects she manages.
use super::{event, lock};
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::{self, Owner},
    purge,
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::Row;
use uuid::Uuid;

// Keep each statement, including its per-file FK checks, under the database deadline.
pub(crate) const FILE_BATCH: usize = 1_500;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Papierkorb geändert oder leer. Bitte erneut prüfen.",
);
const IN_USE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Mindestens ein Eintrag wird noch verwendet. Es wurde nichts gelöscht.",
);

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Selection {
    #[serde(default, deserialize_with = "library_id")]
    library: Option<Uuid>,
    all: Option<bool>,
    files: Option<Vec<Uuid>>,
    confirmation: Option<String>,
}

// Only absence selects Drive. An explicit null must never widen a Photos request.
fn library_id<'de, D: serde::Deserializer<'de>>(input: D) -> Result<Option<Uuid>, D::Error> {
    <Uuid as serde::Deserialize>::deserialize(input).map(Some)
}

// The regular photo lookup follows only live folders. A trashed descendant is
// still part of the library for the purpose of permanent deletion.
pub(crate) async fn protected_folders(
    tx: &mut RequestTransaction,
    owner: &Owner,
) -> Result<Vec<Uuid>, ApiError> {
    Ok(sqlx::query_scalar(
        "WITH RECURSIVE protected(id) AS (
            SELECT folder_id FROM photo_libraries WHERE data_owner=$1::text::lumen_data_owner
            UNION SELECT f.id FROM file_folders f JOIN protected p ON f.parent_id=p.id
            WHERE f.data_owner=$1::text::lumen_data_owner
        ) SELECT id FROM protected",
    )
    .bind(owner.sql())
    .fetch_all(tx.connection())
    .await?)
}

/// Whose Drive trash she may empty, among the entries named or all of it: her own and those of the projects she
/// manages. Each with the chosen files that lie there.
pub(crate) async fn owners(
    tx: &mut RequestTransaction,
    chosen: Option<&[Uuid]>,
) -> Result<Vec<(Owner, Vec<Uuid>)>, ApiError> {
    let rows: Vec<(Uuid, Option<Uuid>, Vec<Uuid>)> = sqlx::query_as(
        "SELECT (data_owner).user_id,(data_owner).project_id,
            coalesce(array_agg(id ORDER BY id) FILTER(WHERE $1::uuid[] IS NOT NULL),'{}')
         FROM (
            SELECT data_owner,id FROM files WHERE trashed AND purpose='user' AND current
              AND ($1::uuid[] IS NULL OR id=ANY($1))
            UNION ALL SELECT data_owner,id FROM file_folders WHERE trashed AND $1::uuid[] IS NULL
         ) t
         WHERE CASE WHEN (data_owner).project_id IS NULL THEN (data_owner).user_id=lumen_uid()
            ELSE lumen_data_role(data_owner)='manager' END
         GROUP BY 1,2 ORDER BY 1,2",
    )
    .bind(chosen)
    .fetch_all(tx.connection())
    .await?;
    Ok(rows
        .into_iter()
        .map(|(user, project, files)| (Owner(user, project), files))
        .collect())
}

struct Trash {
    versions: Vec<Uuid>,
    families: Vec<Uuid>,
    folders: Vec<Uuid>,
    files: Vec<Value>,
    folder_names: Vec<String>,
    shares: usize,
    snapshot: Value,
    derivatives: Vec<Uuid>,
    /// Why nothing of it goes, and the line if it is a project's trash that stays behind.
    blocker: Option<(String, String)>,
}

/// Only the active private library. Include a trashed Live Photo companion in the
/// signed preview, using the same folder, name and tie break as photo_page_details.sql.
async fn photo_selection(
    tx: &mut RequestTransaction,
    owner: &Owner,
    library: Uuid,
    selection: Option<&[Uuid]>,
) -> Result<(Vec<Uuid>, Value), ApiError> {
    let (folder, revision): (Uuid, i64) = sqlx::query_as(
        "SELECT folder_id,revision::bigint FROM photo_libraries
         WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND enabled
           AND lumen_photo_contains(data_owner,folder_id) FOR UPDATE",
    )
    .bind(library)
    .bind(owner.sql())
    .fetch_optional(tx.connection())
    .await?
    .ok_or(CHANGED)?;
    let sql = format!(
        "WITH bin AS MATERIALIZED (
            SELECT f.id,f.folder_id,f.name,f.mime,f.created FROM files f
            WHERE f.data_owner=$1::text::lumen_data_owner AND f.trashed AND {}
         ), chosen AS (
            SELECT * FROM bin WHERE $3::uuid[] IS NULL OR id=ANY($3)
         ), companions AS (
            SELECT DISTINCT ON (s.id) v.id,s.id AS still FROM chosen s JOIN bin v ON s.folder_id=v.folder_id
              AND lower(v.name)=lower(regexp_replace(s.name,'[.][^.]+$','')) || '.mov'
            WHERE $3::uuid[] IS NOT NULL AND s.mime IN ('image/jpeg','image/heic','image/heif')
              AND v.mime='video/quicktime' ORDER BY s.id,v.created DESC,v.id DESC
         ) SELECT id,true FROM chosen UNION ALL SELECT id,false FROM companions",
         crate::photo_catalog::CATALOG
    );
    let rows: Vec<(Uuid, bool)> = sqlx::query_as(sqlx::AssertSqlSafe(sql))
        .bind(owner.sql())
        .bind(crate::photo_catalog::mimes())
        .bind(selection)
        .fetch_all(tx.connection())
        .await?;
    if selection
        .is_some_and(|ids| ids.len() != rows.iter().filter(|(_, selected)| *selected).count())
    {
        return Err(CHANGED);
    }
    let mut ids: Vec<_> = rows.into_iter().map(|(id, _)| id).collect();
    ids.sort_unstable();
    ids.dedup();
    Ok((ids, json!([library, folder, revision])))
}

async fn resolve(
    tx: &mut RequestTransaction,
    owner: &Owner,
    selection: Option<&[Uuid]>,
    library: Option<Uuid>,
) -> Result<Trash, ApiError> {
    let mut state = Vec::new();
    let (folders_in_scope, photos) = if let Some(library) = library {
        let (ids, stamp) = photo_selection(tx, owner, library, selection).await?;
        state.push(stamp);
        (
            sqlx::query_scalar("SELECT lumen_photo_folders()")
                .fetch_all(tx.connection())
                .await?,
            Some(ids),
        )
    } else {
        (protected_folders(tx, owner).await?, None)
    };
    let chosen = photos.as_deref().or(selection);
    let dirs = sqlx::query(
        "SELECT id,name,parent_id,revision::bigint AS revision FROM file_folders WHERE data_owner=$1::text::lumen_data_owner
         AND $2 AND trashed AND NOT id=ANY($3) ORDER BY id FOR UPDATE"
    ).bind(owner.sql()).bind(chosen.is_none()).bind(&folders_in_scope).fetch_all(tx.connection()).await?;
    let mut folders = Vec::new();
    let mut folder_names = Vec::new();
    for row in dirs {
        let id: Uuid = row.try_get("id")?;
        folders.push(id);
        let name: &str = row.try_get("name")?;
        folder_names.push(name.to_owned());
        state.push(json!([
            id,
            name,
            row.try_get::<Option<Uuid>, _>("parent_id")?,
            row.try_get::<i64, _>("revision")?
        ]));
    }
    let rows = sqlx::query(
        "WITH chosen AS (
           SELECT family FROM files WHERE data_owner=$1::text::lumen_data_owner AND purpose='user'
             AND current AND trashed AND ($2::uuid[] IS NULL OR id=ANY($2))
             AND coalesce(folder_id=ANY($3),false)=$4
         )
         SELECT id,family,name,current,revision::bigint AS revision,folder_id,
            (trashed AND purpose='user' AND coalesce(folder_id=ANY($3),false)=$4) AS eligible
         FROM files WHERE data_owner=$1::text::lumen_data_owner AND family IN (SELECT family FROM chosen)
         ORDER BY family,current DESC,id FOR UPDATE"
    ).persistent(false).bind(owner.sql()).bind(chosen).bind(&folders_in_scope).bind(library.is_some()).fetch_all(tx.connection()).await?;
    let mut versions = Vec::new();
    let mut families = Vec::new();
    let mut files: Vec<Value> = Vec::new();
    let mut parents = folders.clone();
    let mut names = std::collections::HashMap::new();
    for row in rows {
        if !row.try_get::<bool, _>("eligible")? {
            return Err(IN_USE);
        }
        let id: Uuid = row.try_get("id")?;
        let family: Uuid = row.try_get("family")?;
        let name: &str = row.try_get("name")?;
        let folder: Option<Uuid> = row.try_get("folder_id")?;
        let current: bool = row.try_get("current")?;
        if current {
            families.push(family);
            parents.extend(folder);
            files.push(json!({"id":id,"name":name,"versions":1}));
        } else {
            let file = files.last_mut().ok_or(CHANGED)?;
            file["versions"] = json!(file["versions"].as_u64().ok_or(CHANGED)? + 1);
        }
        names.insert(id, files.len() - 1);
        versions.push(id);
        state.push(json!([
            id,
            family,
            name,
            current,
            row.try_get::<i64, _>("revision")?,
            folder
        ]));
    }
    if chosen.is_some_and(|s| s.len() != files.len()) {
        return Err(CHANGED);
    }
    let links = tx.photo_dependents(owner, &versions).await?;
    state.push(json!(links));
    let mut derivatives = Vec::new();
    for (id, source, _, retire) in links {
        if retire {
            let position = *names.get(&source).ok_or(CHANGED)?;
            names.insert(id, position);
            derivatives.push(id);
        }
    }
    derivatives.dedup();
    let mut ids = versions.clone();
    ids.extend_from_slice(&derivatives);
    let blocker = if let Some((file, message, stays)) = tx.trash_blocker(&ids).await? {
        let position = *names.get(&file).ok_or(CHANGED)?;
        let name = files[position]["name"].as_str().ok_or(CHANGED)?;
        let language = crate::english::chosen(tx).await?;
        let say = |sentence| crate::english::say(language, sentence).replace("{0}", name);
        Some((say(message), say(stays)))
    } else {
        None
    };
    if !folders.is_empty()
        && sqlx::query_scalar::<_, bool>(
            "SELECT EXISTS(SELECT 1 FROM files WHERE folder_id=ANY($1) AND NOT id=ANY($2))
          OR EXISTS(SELECT 1 FROM file_folders WHERE parent_id=ANY($1) AND NOT id=ANY($1))",
        )
        .bind(&folders)
        .bind(&versions)
        .fetch_one(tx.connection())
        .await?
    {
        return Err(IN_USE);
    }
    let mut direct = 0usize;
    for (own, grant) in tx
        .trash_shares(owner.1.is_some(), &families, &folders, &parents)
        .await?
    {
        direct += usize::from(own);
        state.push(grant.0);
    }
    let snapshot = json!([owner.0, owner.1, state]);
    Ok(Trash {
        versions,
        families,
        folders,
        files,
        folder_names,
        shares: direct,
        snapshot,
        derivatives,
        blocker,
    })
}

fn constrained(error: sqlx::Error) -> ApiError {
    if error
        .as_database_error()
        .is_some_and(|e| matches!(e.code().as_deref(), Some("23503" | "23505")))
    {
        IN_USE
    } else {
        error.into()
    }
}

async fn remove(tx: &mut RequestTransaction, owner: &Owner, trash: &Trash) -> Result<(), ApiError> {
    tx.drop_trash_shares(owner.1.is_some(), &trash.families, &trash.folders)
        .await?;
    tx.retire_photo_data(owner, &trash.versions, &trash.families, false)
        .await?;
    // One transaction. Each FK trigger runs once per deleted file, so limit the
    // work of a statement, not the size of the trash or the person's selection.
    let mut objects = std::collections::BTreeSet::new();
    for (ids, derived) in [(&trash.derivatives, true), (&trash.versions, false)] {
        for chunk in ids.chunks(FILE_BATCH) {
            let removed:Vec<(String,String)> = sqlx::query_as(
                "WITH removed AS (
                   DELETE FROM files WHERE data_owner=$1::text::lumen_data_owner AND id=ANY($2)
                     AND CASE WHEN $3 THEN purpose IN ('photo_preview','task_result') ELSE purpose='user' AND trashed END
                   RETURNING data_owner,id,storage_target,coalesce(storage_key,id::text) AS key
                 ), logged AS (
                   INSERT INTO events(data_owner,kind,payload)
                   SELECT data_owner,'file.purged',jsonb_build_object('id',id) FROM removed
                 ) SELECT storage_target,key FROM removed"
            ).bind(owner.sql()).bind(chunk).bind(derived).fetch_all(tx.connection()).await.map_err(constrained)?;
            if removed.len() != chunk.len() {
                return Err(CHANGED);
            }
            objects.extend(removed);
        }
    }
    // Shared keys may cross batches. A concurrent collector could consume a pre-existing
    // marker, so a collision must still roll back the entire confirmation.
    let (targets, keys): (Vec<_>, Vec<_>) = objects.into_iter().unzip();
    sqlx::query(
        "INSERT INTO storage_gc(target_id,key) SELECT * FROM unnest($1::text[],$2::text[])",
    )
    .bind(&targets)
    .bind(&keys)
    .execute(tx.connection())
    .await
    .map_err(constrained)?;
    let dirs = sqlx::query(
        "WITH removed AS (
           DELETE FROM file_folders WHERE data_owner=$1::text::lumen_data_owner AND trashed AND id=ANY($2)
           RETURNING data_owner,id
         ) INSERT INTO events(data_owner,kind,payload)
         SELECT data_owner,'folder.purged',jsonb_build_object('id',id) FROM removed"
    ).bind(owner.sql()).bind(&trash.folders).execute(tx.connection()).await.map_err(constrained)?;
    if dirs.rows_affected() != trash.folders.len() as u64 {
        return Err(CHANGED);
    }
    event(tx, owner, "drive.purged", json!({"id":owner.0})).await
}

type Answer = (StatusCode, [(&'static str, &'static str); 1], Json<Value>);

fn refused(detail: String) -> Answer {
    (
        StatusCode::CONFLICT,
        [("cache-control", "no-store")],
        Json(json!({"detail":detail})),
    )
}

pub async fn purge(
    State(database): State<Database>,
    headers: HeaderMap,
    Json(mut body): Json<Selection>,
) -> Result<Answer, ApiError> {
    let area = if body.library.is_some() {
        "photos"
    } else {
        "drive"
    };
    let mut tx = database
        .begin(&headers, &Method::POST, Scope::Area(area))
        .await?;
    purge::person(&mut tx).await?;
    match (body.all, &mut body.files) {
        (Some(true), None) => (),
        (None, Some(files)) if !files.is_empty() => {
            files.sort_unstable();
            if files.windows(2).any(|pair| pair[0] == pair[1]) {
                return Err(invalid());
            }
        }
        _ => return Err(invalid()),
    }
    // Her phone and the chat window of her desktop: only with the device's right, and against its revocation.
    if !matches!(tx.session.device, crate::access::Device::Browser) {
        file_upload::mobile_lock(&mut tx, body.library.is_some()).await?;
    }
    let chosen = body.files.as_deref();
    let scope = if body.library.is_some() {
        // The private Photos library alone, as before.
        let me = Owner(tx.session.id, None);
        vec![(me, chosen.unwrap_or_default().to_vec())]
    } else {
        owners(&mut tx, chosen).await?
    };
    if chosen.is_some_and(|c| c.len() != scope.iter().map(|(_, f)| f.len()).sum::<usize>()) {
        return Err(CHANGED);
    }
    for (owner, _) in &scope {
        lock(&mut tx, owner).await?;
    }
    let language = crate::english::chosen(&mut tx).await?;
    let mut bins = Vec::new();
    let (mut files, mut folders, mut versions, mut shares) = (Vec::new(), Vec::new(), 0, 0);
    let mut state = Vec::new();
    // A project's trash something holds stays behind when everything is asked for, and is named.
    let mut stays = Vec::new();
    for (owner, of_owner) in scope {
        // The role again, now that the lock holds it still.
        let project: Option<String> = match owner.1 {
            None => None,
            Some(id) => sqlx::query_scalar(
                "SELECT title FROM project_collections WHERE id=$1 AND lumen_collection_role(id)='manager'",
            )
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .map(Some)
            .ok_or(CHANGED)?,
        };
        let selection = chosen.map(|_| of_owner.as_slice());
        let left_out = owner.1.filter(|_| chosen.is_none()).zip(project.as_deref());
        let mut trash = match (
            resolve(&mut tx, &owner, selection, body.library).await,
            left_out,
        ) {
            (Err(error), Some((id, title))) if error.1 == IN_USE.1 => {
                let line =
                    "Projekt „{0}“: Ein Eintrag wird noch verwendet. Sein Papierkorb bleibt.";
                let reason = crate::english::say(language, line).replace("{0}", title);
                stays.push(json!({"id":id,"name":title,"reason":reason}));
                continue;
            }
            (trash, _) => trash?,
        };
        if let Some((detail, reason)) = trash.blocker.take() {
            let Some((id, title)) = left_out else {
                return Ok(refused(detail));
            };
            stays.push(json!({"id":id,"name":title,"reason":reason.replace("{1}", title)}));
            continue;
        }
        if trash.files.is_empty() && trash.folder_names.is_empty() {
            continue;
        }
        if let Some(title) = project {
            let title = crate::english::say(language, "Projekt „{0}“").replace("{0}", &title);
            for file in &mut trash.files {
                file["project"] = json!(title);
            }
            for name in &mut trash.folder_names {
                *name = format!("{name} · {title}");
            }
        }
        files.append(&mut trash.files);
        folders.append(&mut trash.folder_names);
        versions += trash.versions.len();
        shares += trash.shares;
        state.push(std::mem::take(&mut trash.snapshot));
        bins.push((owner, trash));
    }
    if bins.is_empty() {
        return match stays.first().and_then(|s| s["reason"].as_str()) {
            Some(reason) => Ok(refused(reason.to_owned())),
            None => Err(CHANGED),
        };
    }
    let message = format!(
        "lumen-drive-trash\n{}",
        json!([tx.session.id, tx.session.csrf, body.library, chosen, state])
    );
    let answer = if let Some(confirmation) = &body.confirmation {
        if !purge::signed(message.as_bytes(), confirmation)? {
            return Err(CHANGED);
        }
        for (owner, trash) in &bins {
            remove(&mut tx, owner, trash).await?;
        }
        json!({"deleted":true})
    } else {
        json!({"files":files, "folders":folders,"versions":versions,"shares":shares,"stays":stays,
            "confirmation":purge::sign(message.as_bytes())?})
    };
    tx.commit().await?;
    Ok((
        StatusCode::OK,
        [("cache-control", "no-store")],
        Json(answer),
    ))
}
