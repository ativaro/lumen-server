//! Read-only mail snapshots bind the selected folder to current account authority.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    mail_folders::{self, Principal, Read},
    mail_transport::{HeaderPage, MessagePage},
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use uuid::Uuid;

pub(crate) async fn validate_references(
    tx: &mut RequestTransaction,
    sources: &[Value],
) -> Result<(), ApiError> {
    let selected = sources
        .iter()
        .filter(|source| source["kind"] == "inbox")
        .collect::<Vec<_>>();
    if selected.is_empty() {
        return Ok(());
    }
    let ids = selected
        .iter()
        .map(|source| crate::automation_policy::id(source, "id"))
        .collect::<Result<Vec<_>, _>>()?;
    let current: Vec<(Uuid, String)> = sqlx::query_as(
        "SELECT id,encode(sha256(convert_to(metadata::text,'UTF8')),'hex') FROM inbox_message_states WHERE id=ANY($1) ORDER BY id FOR SHARE",
    )
    .bind(ids)
    .fetch_all(tx.connection())
    .await?;
    if selected.iter().any(|source| {
        !current.iter().any(|(id, revision)| {
            source["id"] == json!(id) && source["reference_metadata_sha256"] == *revision
        })
    }) {
        return Err(changed());
    }
    Ok(())
}

fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die beobachteten Nachrichten oder ihre Freigabe wurden geändert.",
    )
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Selection {
    kind: String,
    pub account_id: Uuid,
    folder: String,
}
pub(crate) struct Capture {
    pub snapshot: Value,
    pub sources: Vec<Value>,
}

pub(crate) async fn fetch(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
    operation: Read,
) -> Result<(Value, Value), ApiError> {
    let (mut tx, row, mut result) = mail_folders::request_as(db, principal, id, operation).await?;
    if result["messages"].is_array() {
        crate::mail_messages::remember(
            &mut tx,
            id,
            result["messages"].as_array_mut().ok_or_else(invalid)?,
        )
        .await?;
    } else {
        let proof = crate::mail_messages::remember_source(&mut tx, id, &mut result).await?;
        result["reference_metadata_sha256"] = json!(proof);
    }
    tx.commit().await?;
    Ok((row, result))
}
pub(crate) async fn capture(
    db: &Database,
    principal: Principal<'_>,
    selection: &Value,
    expected: Option<&Value>,
    refresh: bool,
    content: bool,
) -> Result<Capture, ApiError> {
    let selected: Selection = serde_json::from_value(selection.clone()).map_err(|_| invalid())?;
    if selected.kind != "inbox" {
        return Err(invalid());
    }
    let anchor = Uuid::new_v5(
        &Uuid::NAMESPACE_URL,
        format!(
            "lumen:project-watch:{}",
            crate::file_upload::python_ascii(&crate::file_upload::python_compact(selection))
        )
        .as_bytes(),
    );
    let mut tx = principal.begin(db).await?;
    let (row, _, _) = mail_folders::state(&mut tx, selected.account_id).await?;
    let revision = row["revision"].clone();
    tx.commit().await?;
    if let Some(expected) = expected {
        if expected["id"] != json!(anchor)
            || expected["account_revision"] != revision
            || expected["entries"].as_array().is_none_or(|v| v.len() > 5)
        {
            return Err(changed());
        }
        if !refresh && !content {
            return Ok(Capture {
                snapshot: expected.clone(),
                sources: vec![],
            });
        }
    }
    let entries = if refresh {
        let (row, list) = fetch(
            db,
            principal,
            selected.account_id,
            Read::Headers(HeaderPage {
                folder: selected.folder.clone(),
                before: None,
                search: String::new(),
                include_folders: false,
            }),
        )
        .await?;
        if row["revision"] != revision {
            return Err(changed());
        }
        list["messages"]
            .as_array()
            .ok_or_else(invalid)?
            .iter()
            .take(5)
            .cloned()
            .collect::<Vec<_>>()
    } else {
        expected.ok_or_else(changed)?["entries"]
            .as_array()
            .ok_or_else(invalid)?
            .clone()
    };
    let (mut records, mut sources) = (vec![], vec![]);
    for entry in entries {
        let uid = entry["uid"]
            .as_u64()
            .and_then(|v| u32::try_from(v).ok())
            .filter(|v| *v > 0)
            .ok_or_else(changed)?;
        let validity = entry["validity"]
            .as_str()
            .and_then(|v| v.parse::<u32>().ok())
            .filter(|v| *v > 0)
            .ok_or_else(changed)?;
        let (row, mail) = fetch(
            db,
            principal,
            selected.account_id,
            Read::Message(MessagePage {
                folder: selected.folder.clone(),
                uid,
                validity,
            }),
        )
        .await?;
        if row["revision"] != revision || mail["truncated"] == true {
            return Err(changed());
        }
        let body = crate::file_upload::python_json(
            &json!({"subject":mail["subject"],"sender":mail["sender"],"sent":mail["sent"],"body":mail["body"]}),
        );
        let digest: String = Sha256::digest(body.as_bytes())
            .iter()
            .map(|v| format!("{v:02x}"))
            .collect();
        let source_revision = i64::from_str_radix(&digest[..12], 16).map_err(|_| invalid())? + 1;
        records.push(json!({"id":mail["reference_id"],"uid":uid,"validity":validity.to_string(),"sha256":digest,"revision":source_revision}));
        if content {
            sources.push(json!({"id":mail["reference_id"],"kind":"inbox","anchor_id":anchor,"title":mail["subject"],"revision":source_revision,"body":body,"reference_metadata_sha256":mail["reference_metadata_sha256"]}));
        }
    }
    let snapshot = json!({"id":anchor,"account_revision":revision,"entries":records});
    if !refresh && expected.is_some_and(|v| *v != snapshot) {
        return Err(changed());
    }
    Ok(Capture { snapshot, sources })
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Ticket {
    purpose: String,
    user_id: Uuid,
    project_id: Option<Uuid>,
    selection: Value,
    expected: Option<Value>,
    refresh: bool,
    content: bool,
}
pub(crate) async fn internal(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let denied = || ApiError(StatusCode::FORBIDDEN, "Ungültiger Beobachtungsauftrag.");
    let mut auth = headers.get_all("authorization").iter();
    let token = auth
        .next()
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .ok_or_else(denied)?;
    if auth.next().is_some() {
        return Err(denied());
    }
    let ticket: Ticket =
        serde_json::from_value(crate::service_config::ticket(token, 60)?).map_err(|_| denied())?;
    if ticket.purpose != "project-watch-mail" {
        return Err(denied());
    }
    let value = tokio::time::timeout(
        std::time::Duration::from_secs(35),
        capture(
            &db,
            Principal::Observation(ticket.user_id, ticket.project_id),
            &ticket.selection,
            ticket.expected.as_ref(),
            ticket.refresh,
            ticket.content,
        ),
    )
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::GATEWAY_TIMEOUT,
            "Die Mailquelle antwortet nicht rechtzeitig.",
        )
    })??;
    Ok(Json(
        json!({"snapshot":value.snapshot,"sources":value.sources}),
    ))
}
