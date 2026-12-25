//! Explicit task and paired-device publication share the normal delivery queue.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    notification_delivery::{self, Notice},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Send {
    kind: String,
    title: String,
    body: String,
    idempotency_key: Option<Uuid>,
    task_id: Option<Uuid>,
    evidence: Option<Vec<Uuid>>,
    next_step: Option<String>,
}

/// A refusal the model can act on: the field and what holds, in a fixed text and never with a value of the call.
fn refuse(text: &'static str) -> ApiError {
    ApiError(StatusCode::UNPROCESSABLE_ENTITY, text)
}

// A publication belongs to the confirmed effects, not the generation, message text or tool attempt.
// The lock covers the overlap check and publication, including simultaneous calls in the same turn.
async fn outcome(
    call: &mut ToolCall,
    task: Uuid,
    ids: &[Uuid],
) -> Result<(String, Option<i64>), ApiError> {
    if ids.is_empty() || ids.windows(2).any(|pair| pair[0] == pair[1]) {
        return Err(refuse(
            "Ungültige Werkzeugparameter: Feld „evidence“ braucht mindestens eine Kennung, jede nur einmal.",
        ));
    }
    let watched = call.watched();
    let tx = &mut call.request;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-outcome:{task}"))
        .execute(tx.connection())
        .await?;
    let rows: Vec<(Uuid, String, Json<Value>, bool)> = sqlx::query_as(
        "SELECT c.id, c.name, c.result, EXISTS(
            SELECT 1 FROM tasks p
             WHERE p.id=CASE WHEN pg_input_is_valid(c.result->>'id','uuid') THEN (c.result->>'id')::uuid END
               AND p.actor_id=t.actor_id AND p.data_owner=t.data_owner AND lumen_awaited(p)
               AND lumen_root(p.id)=t.id AND p.state='completed' AND NOT p.conversation_deleted
               AND nullif(btrim(p.result),'') IS NOT NULL)
         FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id
         WHERE c.task_id=$1 AND c.id=ANY($2) AND c.actor_id=lumen_uid() AND c.actor_id=t.actor_id
           AND c.data_owner=t.data_owner AND NOT t.conversation_deleted
           AND c.state='completed' AND c.finished IS NOT NULL AND c.error IS NULL
           AND c.result IS NOT NULL AND c.decision_state IS DISTINCT FROM 'pending'",
    )
    .bind(task)
    .bind(ids)
    .fetch_all(tx.connection())
    .await?;
    if rows.len() != ids.len() {
        return Err(refuse(
            "Ungültige Werkzeugparameter: Feld „evidence“: mindestens eine Kennung ist kein abgeschlossener Beleg dieses Laufs. Es zählen nur Änderungen, die dieser Lauf selbst abgeschlossen hat (Zeilen von lumen_conversation_read view=calls mit this_run=true); Belege früherer Züge, anderer Gespräche und offener Schritte nicht. Hast du in diesem Lauf nichts geändert, lass evidence und next_step weg: eine einfache Mitteilung braucht nur kind, title und body.",
        ));
    }
    for (receipt, name, Json(value), answered) in rows {
        let spec = crate::tool_contract::get(&name)?;
        let effect = crate::tool_contract::effect(spec, watched);
        // Some setup operations also create an object in this transaction.
        // Only its declared, server-assigned receipt id proves that outcome.
        let confirmed = match spec.get("created_id_field") {
            Some(field) => {
                field
                    .as_str()
                    .and_then(|key| value.get(key))
                    .and_then(Value::as_str)
                    .and_then(|id| id.parse::<Uuid>().ok())
                    == Some(receipt)
            }
            None => answered,
        };
        if !(effect == Some("changes") || effect == Some("sets_up") && confirmed)
            || !value.as_object().is_some_and(|v| !v.is_empty())
            || value["uncertain"] == true
            || value["isError"] == true
            || !value["error"].is_null()
            || value["created"] == false
            || value["changed"] == false
            || matches!(
                value["state"].as_str(),
                Some("pending" | "failed" | "queued" | "running" | "cancelled")
            )
        {
            return Err(refuse(
                "Ungültige Werkzeugparameter: Feld „evidence“: mindestens ein Beleg zeigt keine bestätigte Änderung (Lesen, Teilaufträge ohne Antwort, unsichere, nicht ausgeführte und gescheiterte Aufrufe zählen nicht). Melde nur, was bestätigt ist.",
            ));
        }
    }
    let keys: Vec<String> = ids.iter().map(ToString::to_string).collect();
    let key = format!(
        "task-outcome:{task}:{}",
        Uuid::new_v5(&task, keys.join(",").as_bytes())
    );
    let found: Option<(i64, String)> = sqlx::query_as(
        "SELECT id,source_key FROM notifications WHERE user_id=lumen_uid() AND task_id=$1
           AND jsonb_exists_any(origin->'evidence',$2) LIMIT 1",
    )
    .bind(task)
    .bind(keys)
    .fetch_optional(tx.connection())
    .await?;
    match found {
        Some((id, stored)) if stored == key => Ok((key, Some(id))),
        Some(_) => Err(refuse(
            "Ungültige Werkzeugparameter: Feld „evidence“: für einen dieser Belege gibt es schon eine Mitteilung mit anderen Belegen. Jeder Beleg wird einmal gemeldet; dieselbe Belegmenge aktualisiert die vorhandene Karte.",
        )),
        None => Ok((key, None)),
    }
}
pub(crate) async fn send(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    // The schema does not check the format of an id: a shortened one or the engine's own call id ends here.
    let args: Send = serde_json::from_value(call.arguments.clone()).map_err(|_| {
        let wrong = call.arguments["evidence"].as_array().is_some_and(|ids| {
            ids.iter()
                .any(|id| id.as_str().is_none_or(|id| id.parse::<Uuid>().is_err()))
        });
        if wrong {
            refuse(
                "Ungültige Werkzeugparameter: Feld „evidence“: jeder Eintrag muss eine Beleg-Kennung (UUID) sein, wie sie lumen_conversation_read view=calls als id liefert.",
            )
        } else {
            invalid()
        }
    })?;
    let task = call.task_id();
    if !matches!(
        args.kind.as_str(),
        "result" | "question" | "suggestion" | "problem"
    ) || task.is_some()
        && (args.idempotency_key.is_some()
            || args.task_id.is_some()
            || args.title.chars().count() > 200)
    {
        return Err(invalid());
    }
    let (mut key, linked) = if let Some(task) = task {
        (format!("task-message:{task}"), Some(task))
    } else {
        if let Some(task) = args.task_id {
            crate::task_api::result(
                &mut call.request,
                task,
                db.origin(),
                crate::task_read::Columns::List,
            )
            .await?;
        }
        (
            format!("message:{}", args.idempotency_key.ok_or_else(invalid)?),
            args.task_id,
        )
    };
    let mut origin = linked.map_or_else(|| json!({}), |id| json!({"kind":"task","id":id}));
    let mut body = args.body;
    let mut existing = None;
    match (task, args.evidence, args.next_step) {
        (_, None, None) => {}
        (Some(id), Some(mut ids), Some(next)) => {
            if args.kind != "result" {
                return Err(refuse(
                    "Ungültige Werkzeugparameter: Feld „kind“: mit evidence und next_step ist nur „result“ möglich. Eine einfache Mitteilung braucht nur kind, title und body.",
                ));
            }
            if body.trim().is_empty() {
                return Err(refuse(
                    "Ungültige Werkzeugparameter: Feld „body“ ist leer: ein Ergebnis mit evidence braucht einen Text, der es nennt.",
                ));
            }
            ids.sort_unstable();
            (key, existing) = outcome(call, id, &ids).await?;
            origin["evidence"] = json!(ids);
            origin["final"] = json!(next.is_empty());
            if !next.is_empty() {
                if next.trim().is_empty() {
                    return Err(refuse(
                        "Ungültige Werkzeugparameter: Feld „next_step“ besteht nur aus Leerzeichen: leer, wenn nichts mehr folgt, sonst der nächste Schritt.",
                    ));
                }
                body.push('\n');
                body.push_str(next.trim());
                if body.chars().count() > 2000 {
                    return Err(refuse(
                        "Ungültige Werkzeugparameter: Felder „body“ und „next_step“ zusammen sind zu lang (höchstens 2000 Zeichen).",
                    ));
                }
            }
        }
        (_, Some(_), None) => {
            return Err(refuse(
                "Ungültige Werkzeugparameter: Feld „next_step“ fehlt: zu evidence gehört next_step (leer nur, wenn danach nichts mehr folgt). Eine einfache Mitteilung braucht nur kind, title und body.",
            ));
        }
        (_, None, Some(_)) => {
            return Err(refuse(
                "Ungültige Werkzeugparameter: Feld „evidence“ fehlt: next_step gehört zu evidence (beide oder keines). Eine einfache Mitteilung braucht nur kind, title und body.",
            ));
        }
        _ => return Err(invalid()),
    }
    let mut prefs = notification_delivery::settings(&mut call.request).await?;
    // What a run she asked from her phone or browser tells her itself is its answer, or part of it: it goes there the
    // same way.
    let hers = match task {
        Some(task) => notification_delivery::from_device(&mut call.request, task).await?,
        None => false,
    };
    if hers {
        prefs = prefs.for_her(&args.kind);
    }
    // A run nobody watches speaks on its own, and so does a program on a paired computer: its notice is
    // proactive, so the person's choice for those holds, and it waits for her quiet time. One she
    // watches answers her at once. What answers her own question from the phone was not unasked: her
    // switch for unasked hints does not hold it back, her quiet time still does.
    let now = jiff::Timestamp::now();
    let alone = !call.watched();
    let visible = if alone || origin["evidence"].is_array() {
        notification_delivery::after_quiet(&mut call.request, now)
            .await?
            .unwrap_or(now)
    } else {
        now
    };
    let id = if let Some(id) = existing {
        id
    } else {
        notification_delivery::publish(
            &mut call.request,
            Notice {
                task_id: linked,
                title: &args.title,
                body: &body,
                kind: &args.kind,
                key: &key,
                origin,
                attention: matches!(args.kind.as_str(), "question" | "problem"),
                proactive: alone && !hers,
                visible,
            },
            &prefs,
        )
        .await?
    };
    let row: Json<Value> = sqlx::query_scalar(
        "SELECT to_jsonb(n) FROM notifications n WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(id)
    .fetch_one(call.request.connection())
    .await?;
    let mut result = crate::notifications::public(row);
    if task.is_some() {
        let devices: i64 =
            sqlx::query_scalar("SELECT count(*) FROM lumen_mobile_notification_recipients()")
                .fetch_one(call.request.connection())
                .await?;
        result["eligible_mobile_devices"] = json!(devices);
        let browsers: i64 = sqlx::query_scalar("SELECT count(*) FROM lumen_web_push_recipients()")
            .fetch_one(call.request.connection())
            .await?;
        result["eligible_browsers"] = json!(browsers);
        // What was stored is what happens: the rule that held for this notice, also the one a notice nobody asked for
        // takes from the switch "also to the phone" (`notification_delivery::schedule`).
        result["delivery_mode"] = result["push_mode"].clone();
    }
    Ok(result)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Page {
    #[serde(default)]
    after: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reminder {
    title: String,
    due: String,
    idempotency_key: Option<Uuid>,
}
pub(crate) async fn execute(
    db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    match call.name.as_str() {
        "lumen_notification_send" => send(db, call).await,
        "lumen_notifications_list" => {
            let args: Page =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            crate::notifications::page_value(&mut call.request, args.after, true, db.origin()).await
        }
        "lumen_notification_state" => {
            crate::code_source::fields(
                &call.arguments,
                &[
                    "identity",
                    "revision",
                    "read",
                    "archived",
                    "resolved",
                    "snoozed_until",
                ],
            )?;
            let id = call.arguments["identity"].as_i64().ok_or_else(invalid)?;
            let revision = call.arguments["revision"].as_i64().ok_or_else(invalid)?;
            let mut value = json!({"revision":revision});
            for field in ["read", "archived", "resolved"] {
                if !call.arguments[field].is_null() {
                    value[field] = json!(call.arguments[field].as_bool().ok_or_else(invalid)?);
                }
            }
            if !call.arguments["snoozed_until"].is_null() {
                let due = call.arguments["snoozed_until"]
                    .as_str()
                    .filter(|s| s.len() <= 64)
                    .ok_or_else(invalid)?;
                value["snoozed_until"] = if due == "now" {
                    Value::Null
                } else {
                    json!(due)
                };
            }
            crate::notifications::change_value(&mut call.request, id, value, db.origin()).await
        }
        "lumen_notification_remind" => {
            let args: Reminder =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            let key = if let Some(task) = call.task_id() {
                if args.idempotency_key.is_some() || args.title.chars().count() > 200 {
                    return Err(invalid());
                }
                Uuid::new_v5(&task, operation.ok_or_else(invalid)?.to_string().as_bytes())
            } else {
                args.idempotency_key.ok_or_else(invalid)?
            };
            let mut made = crate::notifications::remind_value(
                &mut call.request,
                json!({"title":args.title,"due":args.due,"idempotency_key":key}),
            )
            .await?;
            // The reminder is found again by the key it was made under.
            crate::acts::way_back(
                call.allowed(),
                &mut made,
                |reminder| json!({"op":"reminder","reminder":reminder["id"],"key":key,"made":{"kind":"reminder","id":key}}),
            );
            Ok(made)
        }
        _ => Err(invalid()),
    }
}
