//! Mail workflow effects retain the original private reference and draft boundary.
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

pub(crate) fn validate(value: &Value) -> Result<&str, ApiError> {
    validate_with(value, true)
}
pub(crate) fn validate_draft(value: &Value) -> Result<&str, ApiError> {
    validate_with(value, false)
}
fn validate_with(value: &Value, bound: bool) -> Result<&str, ApiError> {
    let action = value["action"].as_str().ok_or_else(invalid)?;
    let fields: &[&str] = match action {
        "move" => &["action", "folder"],
        "label" => &["action", "label"],
        "snooze" => &["action", "minutes"],
        "project" => &["action", "project_id", "revision"],
        "important" | "read" | "unread" | "reply" | "attachments" => &["action"],
        _ => return Err(invalid()),
    };
    if value
        .as_object()
        .is_none_or(|v| v.len() != fields.len() || fields.iter().any(|key| !v.contains_key(*key)))
    {
        return Err(invalid());
    }
    match action {
        "label" => {
            let label = value["label"].as_str().ok_or_else(invalid)?;
            if (bound || !label.is_empty())
                && (label.trim().is_empty()
                    || label.chars().count() > 100
                    || label.chars().any(char::is_control))
            {
                return Err(invalid());
            }
        }
        "snooze"
            if value["minutes"]
                .as_i64()
                .is_none_or(|v| !(1..=43200).contains(&v)) =>
        {
            return Err(invalid());
        }
        "move" => {
            let folder = value["folder"].as_str().ok_or_else(invalid)?;
            if bound || !folder.is_empty() {
                crate::mail_transport::mailbox_name(folder)?;
            }
        }
        "project" => {
            let id = value["project_id"].as_str().ok_or_else(invalid)?;
            if bound || !id.is_empty() {
                id.parse::<Uuid>().map_err(|_| invalid())?;
            }
            if value["revision"]
                .as_i64()
                .is_none_or(|v| v < i64::from(bound))
            {
                return Err(invalid());
            }
        }
        _ => {}
    }
    Ok(action)
}
pub(crate) fn recipients(raw: &str, own: &str) -> Result<Vec<String>, ApiError> {
    if raw.chars().any(char::is_control) || raw.len() > 12000 {
        return Err(invalid());
    }
    let raw = format!("To: {raw}\r\n\r\n");
    let parsed = mail_parser::MessageParser::new()
        .parse(raw.as_bytes())
        .ok_or_else(invalid)?;
    let mut result = Vec::new();
    if let Some(list) = parsed.to() {
        for address in list.mailboxes().filter_map(|v| v.address()) {
            if valid_address(address)
                && !address.eq_ignore_ascii_case(own)
                && !result
                    .iter()
                    .any(|v: &String| v.eq_ignore_ascii_case(address))
            {
                result.push(address.to_owned());
            }
        }
    }
    if result.len() > 100 {
        return Err(invalid());
    }
    Ok(result)
}
pub(crate) async fn request(
    tx: &mut RequestTransaction,
    run: &Value,
    node: &Value,
) -> Result<Option<crate::mail_actions::Action>, ApiError> {
    if node["kind"] != "mail_action" {
        return Ok(None);
    }
    let config = crate::code_plan::config(node)?;
    let action = validate(&config)?;
    if !matches!(action, "important" | "read" | "unread" | "move") {
        return Ok(None);
    }
    let id = run["value"]["remote_proof"]["message_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let revision = if let Some(revision) = run["value"]["remote_version"].as_i64() {
        revision
    } else {
        sqlx::query_scalar("SELECT revision::bigint FROM inbox_message_states WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or_else(invalid)?
    };
    Ok(Some(crate::mail_actions::Action {
        source: None,
        operation_id: crate::code_flow::token(run, node)?,
        messages: vec![crate::mail_actions::Selection { id, revision }],
        action: if action == "important" {
            "star".into()
        } else {
            action.into()
        },
        destination: config["folder"].as_str().map(str::to_owned),
    }))
}
pub(crate) fn reconcile(run: &mut Value, node: &Value, receipt: &Value) -> Result<(), ApiError> {
    // A rule never trashes where Google asks her first: the step says that only she can.
    if receipt["state"] == "rejected" && receipt["detail"] == crate::mail_google::ONLY_HER.1 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            crate::mail_google::ONLY_HER.1,
        ));
    }
    if receipt["id"] != crate::code_flow::token(run, node)?.to_string()
        || receipt["state"] != "accepted"
        || receipt["results"].as_array().is_none_or(|v| v.len() != 1)
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Mailaktion nicht bestätigt. Prüfe den Verlauf; keine automatische Wiederholung.",
        ));
    }
    let row = &receipt["results"][0];
    let mut data = run["value"]["remote_input"].clone();
    if row["reference_id"] != run["value"]["remote_proof"]["message_id"]
        || row["reference_revision"].as_i64().is_none_or(|v| v < 1)
        || row["uid"]
            .as_u64()
            .is_none_or(|v| v == 0 || v > u32::MAX as u64)
    {
        return Err(invalid());
    }
    data["message_id"] = row["reference_id"].clone();
    run["value"]["remote_proof"] = json!({"kind":"message","message_id":row["reference_id"],"message_revision":row["reference_revision"],"signature":crate::code_content::signature(&json!({"validity":row["validity"],"uid":row["uid"],"data":data}))});
    run["value"]["remote_version"] = row["reference_revision"].clone();
    Ok(())
}

pub(crate) async fn perform(
    db: &crate::access::Database,
    tx: &mut RequestTransaction,
    run: &mut Value,
    node: &Value,
    previous: &Value,
    prepared: Option<Result<Value, ApiError>>,
) -> Result<Value, ApiError> {
    let config = crate::code_plan::config(node)?;
    let action = validate(&config)?.to_owned();
    if run["testing"] == true {
        if run["value"]["remote_proof"]["message_id"]
            .as_str()
            .is_none()
        {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Eine tatsächlich eingegangene Mail als Quelle auswählen.",
            ));
        }
        let mut output = previous.clone();
        output["effect"] = json!({"test":true,"kind":"mail_action","action":action});
        return Ok(output);
    }
    if matches!(action.as_str(), "important" | "read" | "unread" | "move") {
        let receipt = prepared.ok_or_else(invalid)??;
        let receipt = &receipt["mail_action"];
        reconcile(run, node, receipt)?;
        let row = &receipt["results"][0];
        let mut output = previous.clone();
        output["effect"] = json!({"kind":"mail_action","id":row["reference_id"],"action":action});
        return Ok(output);
    }
    if action == "attachments" {
        let value = prepared.ok_or_else(invalid)??;
        let files = value["mail_attachments"].as_array().ok_or_else(invalid)?;
        let mut output = previous.clone();
        output["effect"] = json!({"kind":"mail_action","action":"attachments","files":files});
        return Ok(output);
    }
    let id = run["value"]["remote_proof"]["message_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Eine tatsächlich eingegangene Mail als Quelle auswählen.",
        ))?;
    let row: Json<Value> =
        sqlx::query_scalar("SELECT to_jsonb(m) FROM inbox_message_states m WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Originalnachricht nicht gefunden.",
            ))?;
    let account = row.0["account_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let (account, _, _) = crate::mail_folders::state(tx, account).await?;
    let row: Json<Value> =
        sqlx::query_scalar("SELECT to_jsonb(m) FROM inbox_message_states m WHERE id=$1 FOR UPDATE")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    let token = crate::code_flow::token(run, node)?;
    let effect = match action.as_str() {
        "label" => {
            let mut labels = row.0["metadata"]["labels"]
                .as_array()
                .cloned()
                .unwrap_or_default();
            let label = json!(config["label"].as_str().ok_or_else(invalid)?.trim());
            if !labels.contains(&label) {
                labels.push(label);
            }
            if labels.len() > 20 {
                return Err(invalid());
            }
            crate::inbox_messages::organize_in(
                tx,
                id,
                json!({"revision":row.0["revision"],"labels":labels}),
            )
            .await?;
            json!({"id":id,"action":action})
        }
        "snooze" => {
            let until = jiff::Timestamp::now()
                .checked_add(jiff::SignedDuration::from_secs(
                    config["minutes"].as_i64().ok_or_else(invalid)? * 60,
                ))
                .map_err(|_| invalid())?;
            crate::inbox_messages::organize_in(
                tx,
                id,
                json!({"revision":row.0["revision"],"snoozed_until":until.to_string()}),
            )
            .await?;
            json!({"id":id,"action":action})
        }
        "project" => {
            let project = config["project_id"]
                .as_str()
                .and_then(|v| v.parse::<Uuid>().ok())
                .ok_or_else(invalid)?;
            let revision = run["value"]["project_revisions"]
                .get(project.to_string())
                .unwrap_or(&config["revision"])
                .as_i64()
                .ok_or_else(invalid)?;
            let link = Uuid::new_v5(&id, token.to_string().as_bytes());
            let title = row.0["metadata"]["subject"]
                .as_str()
                .filter(|v| !v.is_empty())
                .unwrap_or("Mail aus Lumen Inbox")
                .chars()
                .take(200)
                .collect::<String>();
            let main = crate::access::Database::main_on(tx.connection(), db.origin()).await?;
            let url = format!("{main}/?app=inbox&mail={id}");
            let current =
                crate::project_links::save_web_link(tx, project, link, revision, &title, &url)
                    .await?;
            if run["value"]["project_revisions"].is_null() {
                run["value"]["project_revisions"] = json!({});
            }
            run["value"]["project_revisions"][project.to_string()] = current["revision"].clone();
            json!({"id":project,"mode":"link","url":format!("{}/?app=projects&project={project}",main)})
        }
        "reply" => {
            let body = crate::inbox_draft_write::signed(
                previous["text"].as_str().unwrap_or(""),
                account["preferences"]["signature"].as_str().unwrap_or(""),
            );
            if body.chars().count() > 60000 || body.contains('\0') {
                return Err(invalid());
            }
            let headers = &row.0["metadata"];
            let raw = headers["reply_to"]
                .as_str()
                .filter(|v| !v.is_empty())
                .unwrap_or_else(|| headers["sender"].as_str().unwrap_or(""));
            let recipients = recipients(raw, account["address"].as_str().ok_or_else(invalid)?)?;
            let subject = format!("Re: {}", headers["subject"].as_str().unwrap_or(""))
                .chars()
                .take(200)
                .collect::<String>();
            if subject.contains(['\r', '\n', '\0']) {
                return Err(invalid());
            }
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("mail:{}", tx.session.id))
                .execute(tx.connection())
                .await?;
            let count: i64 = sqlx::query_scalar(
                "SELECT count(*) FROM mail_drafts WHERE created>now()-interval '1 day'",
            )
            .fetch_one(tx.connection())
            .await?;
            if count >= 100 {
                return Err(ApiError(
                    StatusCode::TOO_MANY_REQUESTS,
                    "Maximal 100 Entwürfe pro Tag.",
                ));
            }
            let mut details = json!({"source_id":id,"forwarded":null,"attachments":[],"attachment_sources":{},"image_types":{},"inline_images":{},"cc":[],"bcc":[],"body_html":null,"recipient_text":null,"recipients_valid":true,"sender_name":account["preferences"]["sender_name"].as_str().unwrap_or("")});
            let message = headers["message_id"].as_str().unwrap_or("");
            if valid_message_id(message) {
                let refs = headers["references"]
                    .as_str()
                    .unwrap_or("")
                    .split_whitespace()
                    .filter(|v| valid_message_id(v))
                    .collect::<Vec<_>>();
                let first = refs.len().saturating_sub(19);
                details["in_reply_to"] = json!(message);
                details["references"] = json!([&refs[first..], &[message]].concat().join(" "));
            }
            sqlx::query("INSERT INTO mail_drafts(id,user_id,data_owner,account_id,recipients,subject,body,details) SELECT $1,lumen_uid(),a.data_owner,a.id,$3,$4,$5,$6 FROM mail_accounts a WHERE a.id=$2 AND NOT a.revoked").bind(token).bind(account["id"].as_str().and_then(|v|v.parse::<Uuid>().ok()).ok_or_else(invalid)?).bind(Json(json!(recipients))).bind(subject).bind(body).bind(Json(details)).execute(tx.connection()).await?;
            json!({"id":token,"action":action,"state":"pending"})
        }
        _ => return Err(invalid()),
    };
    if matches!(action.as_str(), "label" | "snooze") {
        let revision: i32 =
            sqlx::query_scalar("SELECT revision FROM inbox_message_states WHERE id=$1")
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
        run["value"]["remote_version"] = json!(revision);
        run["value"]["remote_proof"]["message_revision"] = json!(revision);
    }
    let mut output = previous.clone();
    output["effect"] = effect;
    output["effect"]["kind"] = json!("mail_action");
    Ok(output)
}
pub(crate) fn valid_message_id(value: &str) -> bool {
    value.len() <= 902
        && value.starts_with('<')
        && value.ends_with('>')
        && value.len() > 2
        && !value[1..value.len() - 1]
            .chars()
            .any(|v| v.is_control() || v.is_whitespace() || v == '<' || v == '>')
}

fn valid_address(value: &str) -> bool {
    if value.len() > 254
        || value
            .bytes()
            .any(|v| !(33..=126).contains(&v) || b"<>,;:\"\\".contains(&v))
    {
        return false;
    }
    let Some((name, host)) = value.split_once('@') else {
        return false;
    };
    !name.is_empty()
        && !host.contains('@')
        && host
            .split_once('.')
            .is_some_and(|(a, b)| !a.is_empty() && !b.is_empty())
}
pub(crate) fn folder_label(value: &str) -> Result<String, ApiError> {
    let name = crate::mail_transport::mailbox_name(value)?;
    serde_json::to_string(&name).map_err(|_| invalid())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reply_addresses_preserve_groups_and_reject_header_injection() {
        assert_eq!(
            recipients(
                "Group: Me <me@example.test>, Other <other@example.test>;",
                "ME@example.test"
            )
            .ok(),
            Some(vec!["other@example.test".into()])
        );
        assert!(
            recipients(
                "a@example.test\r\nBcc: other@example.test",
                "own@example.test"
            )
            .is_err()
        );
        assert!(!valid_address("unicode☀@example.test"));
        assert!(!valid_address("address@localhost"));
        assert!(!valid_message_id("<bad\u{1}id>"));
    }
}
