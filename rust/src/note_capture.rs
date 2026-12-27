//! Template descriptors use the same current Notes visibility as document reads.
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use speedate::{
    Date, DateTime, DateTimeConfig, MicrosecondsPrecisionOverflowBehavior, Time, TimeConfig,
};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) fn local_time(value: &Value) -> Result<DateTime, ApiError> {
    // Same parser/config as the pinned Pydantic Core input boundary, without a Python runtime.
    let config = DateTimeConfig {
        time_config: TimeConfig {
            microseconds_precision_overflow_behavior:
                MicrosecondsPrecisionOverflowBehavior::Truncate,
            unix_timestamp_offset: Some(0),
        },
        ..Default::default()
    };
    let result = match value {
        Value::String(value) => DateTime::parse_str_with_config(value, &config).or_else(|_| {
            Date::parse_str_rfc3339(value).map(|date| DateTime {
                date,
                time: Time {
                    hour: 0,
                    minute: 0,
                    second: 0,
                    microsecond: 0,
                    tz_offset: None,
                },
            })
        }),
        Value::Number(value) => {
            if let Some(n) = value.as_i64() {
                DateTime::from_timestamp_with_config(n, 0, &config)
            } else {
                DateTime::from_float_with_config(value.as_f64().ok_or_else(invalid)?, &config)
            }
        }
        _ => return Err(invalid()),
    }
    .map_err(|_| invalid())?;
    if result.date.year == 0 {
        return Err(invalid());
    }
    Ok(result)
}

#[derive(Deserialize)]
struct TemplateDraft {
    title: String,
    now: Value,
    builtin: Option<String>,
    source_id: Option<Uuid>,
    revision: Option<i64>,
}

fn render(text: &str, title: &str, now: DateTime) -> Result<Value, ApiError> {
    let title = title
        .split(lumen_memory::unicode::whitespace)
        .filter(|v| !v.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    if title.is_empty() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Bitte einen Titel eingeben.",
        ));
    }
    let date = now.date.to_string();
    let time = format!("{:02}:{:02}", now.time.hour, now.time.minute);
    let mut rendered = String::with_capacity(text.len() + title.len());
    let mut offset = 0;
    while let Some(start) = text[offset..].find("{{").map(|v| offset + v) {
        rendered.push_str(&text[offset..start]);
        let rest = &text[start + 2..];
        let trimmed = rest.trim_start_matches(lumen_memory::unicode::whitespace);
        let key = ["title", "date", "time"].into_iter().find(|key| {
            trimmed.starts_with(key)
                && trimmed[key.len()..]
                    .trim_start_matches(lumen_memory::unicode::whitespace)
                    .starts_with("}}")
        });
        if let Some(key) = key {
            let after = &trimmed[key.len()..];
            let closing = after.len()
                - after
                    .trim_start_matches(lumen_memory::unicode::whitespace)
                    .len();
            offset = start + 2 + (rest.len() - trimmed.len()) + key.len() + closing + 2;
            rendered.push_str(match key {
                "title" => &title,
                "date" => &date,
                _ => &time,
            });
        } else {
            rendered.push('{');
            offset = start + 1;
        }
    }
    rendered.push_str(&text[offset..]);
    let prefix = crate::note_tags::front(&rendered)
        .map(|v| v.end)
        .unwrap_or(0);
    let mut body = rendered[prefix..].trim_start_matches('\n');
    if body.starts_with("# ") {
        body =
            body[body.find('\n').map(|v| v + 1).unwrap_or(body.len())..].trim_start_matches('\n');
    }
    let body = format!("{}# {title}\n\n{body}", &rendered[..prefix]);
    if body.chars().count() > 200000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Die Vorlage ist zu groß.",
        ));
    }
    Ok(json!({"title":title,"body":body}))
}

/// The templates Lumen brings along, in the person's language.
fn template(builtin: &str, english: bool) -> Option<&'static str> {
    Some(match (builtin, english) {
        ("project", false) => "## Ziel\n\n\n## Nächste Schritte\n\n- [ ] \n\n## Quellen\n\n",
        ("project", true) => "## Goal\n\n\n## Next steps\n\n- [ ] \n\n## Sources\n\n",
        ("meeting", false) => {
            "Datum: {{date}} · {{time}}\n\n## Ergebnisse\n\n\n## Aufgaben\n\n- [ ] \n"
        }
        ("meeting", true) => "Date: {{date}} · {{time}}\n\n## Results\n\n\n## Tasks\n\n- [ ] \n",
        _ => return None,
    })
}

pub(crate) async fn draft(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) = crate::notes::browser_input(&db, request).await?;
    let draft: TemplateDraft = serde_json::from_value(value).map_err(|_| invalid())?;
    if draft.title.is_empty()
        || draft.title.chars().count() > 200
        || draft.revision.is_some_and(|v| v < 1)
        || draft.builtin.is_some() == draft.source_id.is_some()
    {
        return Err(invalid());
    }
    let now = local_time(&draft.now)?;
    let text = if let Some(builtin) = draft.builtin.as_deref() {
        let mut tx = db
            .begin(&headers, &Method::POST, Scope::Area("notes"))
            .await?;
        let english = crate::english::chosen(&mut tx).await?;
        tx.commit().await?;
        template(builtin, english).ok_or_else(invalid)?.to_owned()
    } else {
        let mut tx = db
            .begin(&headers, &Method::POST, Scope::Area("notes"))
            .await?;
        let row: Option<(String, i32)> = sqlx::query_as(
            "SELECT body,revision FROM documents WHERE id=$1 AND kind='note' AND NOT deleted",
        )
        .bind(draft.source_id)
        .fetch_optional(tx.connection())
        .await?;
        let (text, revision) =
            row.ok_or(ApiError(StatusCode::NOT_FOUND, "Vorlage nicht gefunden."))?;
        if Some(i64::from(revision)) != draft.revision {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Vorlage wurde geändert. Bitte erneut auswählen.",
            ));
        }
        tx.commit().await?;
        text
    };
    let result = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        render(&text, &draft.title, now)
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Vorlage konnte nicht verarbeitet werden.",
        )
    })??;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("notes"))
        .await?;
    if let Some(id) = draft.source_id {
        let revision: Option<i32> = sqlx::query_scalar(
            "SELECT revision FROM documents WHERE id=$1 AND kind='note' AND NOT deleted",
        )
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
        if revision.is_none() {
            return Err(ApiError(StatusCode::NOT_FOUND, "Vorlage nicht gefunden."));
        }
        if revision.map(i64::from) != draft.revision {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Vorlage wurde geändert. Bitte erneut auswählen.",
            ));
        }
    }
    tx.commit().await?;
    Ok(Json(result))
}

#[derive(Deserialize)]
struct Daily {
    day: Value,
}
pub(crate) async fn daily(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) = crate::notes::browser_input(&db, request).await?;
    let daily: Daily = serde_json::from_value(value).map_err(|_| invalid())?;
    let date = local_time(&daily.day)?;
    if date.time.total_seconds() != 0 || date.time.microsecond != 0 {
        return Err(invalid());
    }
    let day = date.date.to_string();
    let path = format!("Journal/{day}.md");
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("notes"))
        .await?;
    let owner = crate::file_upload::Owner(tx.session.id, None);
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("memory-sync:{}", owner.key()))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await?;
    let existing:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(d) FROM documents d WHERE data_owner=$1::text::lumen_data_owner AND kind='note' AND NOT deleted AND note_path=$2").bind(owner.sql()).bind(&path).fetch_optional(tx.connection()).await?;
    let mut row = if let Some(row) = existing {
        row.0
    } else {
        let english = crate::english::chosen(&mut tx).await?;
        let body = crate::english::say(
            english,
            &format!("# {day}\n\n## Heute wichtig\n\n- [ ] \n\n## Notizen\n\n"),
        );
        let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path) VALUES($1,$2::text::lumen_data_owner,$3,'note',$4,$5,$6) RETURNING to_jsonb(documents)")
            .bind(Uuid::new_v4()).bind(owner.sql()).bind(tx.session.id).bind(&day).bind(body).bind(&path).fetch_one(tx.connection()).await?;
        crate::notes::document_event(&mut tx, &owner, "document.changed", &row.0, false).await?;
        row.0
    };
    tx.commit().await?;
    let result = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        row["can_write"] = json!(true);
        row["tags"] = json!(crate::note_tags::tags(row["body"].as_str().unwrap_or("")));
        row["checklist"] = crate::note_checklist::summary(row["body"].as_str().unwrap_or(""));
        crate::file_read::public(row)
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Notiz konnte nicht verarbeitet werden.",
        )
    })?;
    db.begin(&headers, &Method::POST, Scope::Area("notes"))
        .await?
        .commit()
        .await?;
    Ok(Json(result))
}

pub(crate) async fn templates(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let query = params.get("q").map(String::as_str).unwrap_or("");
    if query.chars().count() > 200 || query.contains('\0') {
        return Err(invalid());
    }
    let rows: Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'revision',revision,'key',id::text) FROM documents WHERE kind='note' AND NOT deleted AND (collection='Vorlagen' OR starts_with(collection,'Vorlagen/')) AND strpos(lower(title),lower($1))>0 ORDER BY title,id LIMIT 100")
        .bind(query).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    let mut values = vec![
        json!({"key":"project","title":"Projekt","id":null,"revision":null}),
        json!({"key":"meeting","title":"Besprechung","id":null,"revision":null}),
    ];
    values.extend(rows.into_iter().map(|v| v.0));
    Ok(Json(json!(values)))
}
