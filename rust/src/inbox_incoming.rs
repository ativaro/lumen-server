//! Explicit source-part copies preserve the current mailbox and draft bindings.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    inbox_attachment_upload::{self as uploads, Upload},
    inbox_drafts,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Part {
    operation_id: Uuid,
    source_id: Uuid,
    revision: i32,
}

#[derive(Deserialize)]
pub(crate) struct Compose {
    mode: String,
}

pub(crate) async fn compose(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    Query(query): Query<Compose>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    if !matches!(query.mode.as_str(), "reply" | "reply_all" | "forward") {
        return Err(invalid());
    }
    let Json(source) =
        crate::inbox_messages::read(State(db.clone()), Path(id), headers.clone()).await?;
    let mut tx = inbox_drafts::begin(&db, &headers, &Method::GET).await?;
    let result = start(&mut tx, &source, id, &query.mode).await?;
    tx.commit().await?;
    Ok(Json(result))
}

/// What „Antworten“, „Allen antworten“ and „Weiterleiten“ start a draft with, from the read mail `source` with the
/// reference `id`: for the app (`compose`) and for a forward Lumen makes (`inbox_draft_tool`).
pub(crate) async fn start(
    tx: &mut RequestTransaction,
    source: &Value,
    id: Uuid,
    mode: &str,
) -> Result<Value, ApiError> {
    let account = crate::drive_edit::id(source, "account_id")?.ok_or_else(invalid)?;
    let (account, _) = crate::mail_folders::account(tx, account, false).await?;
    let own = account["address"].as_str().ok_or_else(invalid)?;
    let text = |key| source.get(key).and_then(Value::as_str).unwrap_or("");
    let forward = mode == "forward";
    // Google does not hand the files of its mails out; forwarding from that mailbox takes them along itself.
    let files = forward && crate::mail_google::connection(&account).is_none();
    let mut recipients = if forward {
        vec![]
    } else {
        crate::code_mail::recipients(
            if text("reply_to").is_empty() {
                text("sender")
            } else {
                text("reply_to")
            },
            own,
        )?
    };
    let mut cc = if mode == "reply_all" {
        crate::code_mail::recipients(&format!("{},{}", text("to"), text("cc")), own)?
    } else {
        vec![]
    };
    cc.retain(|v| !recipients.iter().any(|r| r.eq_ignore_ascii_case(v)));
    let from = crate::inbox_bridge::reply(
        &account,
        text("to"),
        text("cc"),
        forward,
        &mut recipients,
        &mut cc,
    )?;
    let signature = account["preferences"]["signature"].as_str().unwrap_or("");
    let mut result = json!({"id":Uuid::new_v4(),"revision":0,"account_id":account["id"],"recipients":recipients,"cc":cc,"bcc":[],"source_id":id,
        "source_attachments":if files{source.get("attachments").cloned().unwrap_or_else(||json!([]))}else{json!([])},
        "subject":format!("{}{}",if forward{"Fwd: "}else{"Re: "},text("subject")).chars().take(200).collect::<String>(),"body":crate::inbox_draft_write::signed("",signature),"forward":forward});
    if let Some(from) = from {
        result["from_address"] = json!(from);
    }
    if forward {
        result["forwarded"] = crate::mail_forward::snapshot(source);
    }
    Ok(result)
}

pub(crate) async fn forward_part(
    State(db): State<Database>,
    Path((draft, part)): Path<(Uuid, usize)>,
    headers: HeaderMap,
    Json(body): Json<Part>,
) -> Result<Json<Value>, ApiError> {
    if body.revision < 1 {
        return Err(invalid());
    }
    if part >= 1000 {
        return Err(ApiError(StatusCode::NOT_FOUND, "Anhang nicht gefunden."));
    }
    let id = Uuid::new_v5(
        &draft,
        format!("{}:{}:{part}", body.operation_id, body.source_id).as_bytes(),
    );
    let mut tx = inbox_drafts::begin(&db, &headers, &Method::POST).await?;
    let current = inbox_drafts::active(&mut tx, draft).await?;
    if current["details"]["source_id"] != body.source_id.to_string() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Anhang gehört nicht zur Originalmail dieses Entwurfs.",
        ));
    }
    let source = crate::inbox_messages::reference(&mut tx, body.source_id, false).await?;
    if current["state"] != "pending" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Entwurf ist nicht mehr offen.",
        ));
    }
    let old:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_draft_attachments WHERE id=$1 AND draft_id=$2 AND ready AND NOT removed)")
        .bind(id).bind(draft).fetch_one(tx.connection()).await?;
    if old {
        let result = inbox_drafts::public(current, true)?;
        tx.commit().await?;
        return Ok(Json(result));
    }
    if current["revision"] != body.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Entwurf inzwischen geändert. Bitte neu laden.",
        ));
    }
    tx.commit().await?;
    let slot = db.upload_slot().await?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let temporary = tokio::task::spawn_blocking(tempfile::tempfile)
            .await
            .map_err(|_| invalid())?
            .map_err(crate::file_write::io_error)?;
        let output = temporary.try_clone().map_err(crate::file_write::io_error)?;
        let account = crate::drive_edit::id(&source, "account_id")?.ok_or_else(invalid)?;
        let uid = source["uid"]
            .as_u64()
            .and_then(|v| u32::try_from(v).ok())
            .ok_or_else(invalid)?;
        let validity = source["validity"]
            .as_u64()
            .and_then(|v| u32::try_from(v).ok())
            .ok_or_else(invalid)?;
        let (mut tx, _, value) = crate::mail_folders::request(
            &db,
            &headers,
            account,
            crate::mail_folders::Read::Attachment(crate::mail_transport::AttachmentPage {
                message: crate::mail_transport::MessagePage {
                    folder: source["folder"].as_str().ok_or_else(invalid)?.into(),
                    uid,
                    validity,
                },
                part,
                output: crate::mail_transport::AttachmentOutput::File(output),
                limit: crate::file_upload::quota()?,
            }),
        )
        .await?;
        let current = crate::inbox_messages::reference(&mut tx, body.source_id, false).await?;
        if ["account_id", "folder", "uid", "validity"]
            .iter()
            .any(|k| current[*k] != source[*k])
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Mail wurde inzwischen verschoben. Bitte neu laden.",
            ));
        }
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
            .execute(tx.connection())
            .await?;
        let size = value["size"].as_u64().ok_or_else(invalid)?;
        let target = tx.app_data_target().await?;
        uploads::capacity(&mut tx, &target, size, false).await?;
        let mut file = tokio::fs::File::from_std(temporary);
        let mime = uploads::image(&mut file, size).await?;
        let result = uploads::save(
            &db,
            &headers,
            Upload {
                draft,
                id,
                revision: body.revision,
                name: crate::file_upload::filename(value["name"].as_str().ok_or_else(invalid)?)?,
                size,
                sha: value["sha256"].as_str().ok_or_else(invalid)?.into(),
                mime,
                inline: false,
                source: None,
            },
            file,
        )
        .await?;
        tx.commit().await?;
        Ok(result)
    })
    .await
}
