//! A connected service asks in the middle of an app's call (`service_client`; what it asks and what goes back is
//! `mcp_questions`). The question is kept here until the very same call is made again with her answer, at most as long
//! as a run waits. Without her answer nothing is sent.
//!
//! For her click the card travels back with the answer to her request (`carry`), the page shows it and then makes the
//! same request again (`web/src/service-question.tsx`): an app does nothing for it but let the error through.
//!
//! Background work names itself first (`Service::background`). She gets a Mitteilung and the work stays as it is. The
//! app leaves it alone while its question is open,
//! `NOT EXISTS(SELECT 1 FROM service_questions q WHERE q.work=<its name> AND q.state='open' AND q.expires>now())`,
//! and then makes the same call again. That goes out with her answer, or fails once with `DECLINED` or `EXPIRED`.
//!
//! What an app has to keep to: the same work makes exactly the same call again (no new time or id in the arguments),
//! its name changes when what is to be done changes (carry the revision), and whatever it did before the call that
//! asked may be done once more. An answer is not yet a yes: the service's own choices may well say no.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mcp_questions::{self, Question},
    notification_delivery::{self, Notice},
    service_calls::RUN_WAITS_DAYS,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
    middleware::Next,
    response::{IntoResponse, Response},
};
use jiff::{SignedDuration, Timestamp, tz::TimeZone};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::cell::RefCell;
use uuid::Uuid;

pub(crate) const ASKED: ApiError = ApiError(
    StatusCode::PRECONDITION_REQUIRED,
    "Der Dienst fragt nach. Bis zu deiner Antwort ist nichts ausgeführt.",
);
pub(crate) const DECLINED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Nicht ausgeführt: Du hast die Frage des Dienstes abgelehnt.",
);
pub(crate) const EXPIRED: ApiError = ApiError(
    StatusCode::GONE,
    "Nicht ausgeführt: Die Frage des Dienstes wurde nicht rechtzeitig beantwortet.",
);
/// A form that asks for a secret, another page to open, or a shape no card can hold.
pub(crate) const UNSHOWABLE: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Der Dienst fragt etwas, das Lumen nicht zeigen kann. Nichts ist ausgeführt.",
);
const RUNNING: ApiError = ApiError(StatusCode::CONFLICT, "Dieser Aufruf läuft schon.");
const CLOSED: ApiError = ApiError(StatusCode::CONFLICT, "Diese Frage ist nicht mehr offen.");

tokio::task_local! {
    /// The card of the question the running work ran into.
    static RAISED: RefCell<Option<Value>>;
}

/// Runs `work`; the second value is the card of a question it ran into.
pub(crate) async fn raised<T>(work: impl Future<Output = T>) -> (T, Option<Value>) {
    RAISED
        .scope(RefCell::new(None), async {
            let done = work.await;
            (done, RAISED.with(RefCell::take))
        })
        .await
}

fn raise(card: Value) {
    // Outside a request (the worker) nobody takes it along; the card is kept all the same.
    let _ = RAISED.try_with(|slot| *slot.borrow_mut() = Some(card));
}

/// The layer of the API: the answer to a request that ran into a question carries its card.
pub(crate) async fn carry(request: Request, next: Next) -> Response {
    let (response, card) = raised(next.run(request)).await;
    match card {
        Some(card) if response.status() == ASKED.0 => (
            ASKED.0,
            [("cache-control", "no-store")],
            Json(json!({"detail":ASKED.1,"question":card})),
        )
            .into_response(),
        _ => response,
    }
}

/// What the page gets of a kept card: never the service's state or her answer.
fn view(id: Uuid, card: &Value) -> Value {
    let mut view = json!({"id":id});
    for key in ["title", "body", "lines", "note", "code"] {
        if let Some(value) = card.get(key) {
            view[key] = value.clone();
        }
    }
    view
}

/// Which call this is: the connection as it stands, the tool and exactly these arguments.
pub(crate) fn call(revision: i64, tool: &str, arguments: &Value) -> Result<String, ApiError> {
    let text = serde_json::to_string(&(revision, tool, arguments)).map_err(|_| invalid())?;
    Ok(crate::access::digest(&text))
}

fn key(id: Uuid) -> String {
    format!("service-question:{id}")
}

/// Her Mitteilung about the question is done.
async fn settled(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    let done = sqlx::query("UPDATE notifications SET resolved=true,read=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1 AND NOT resolved")
        .bind(key(id))
        .execute(tx.connection())
        .await?
        .rows_affected();
    if done > 0 {
        crate::events::account(tx, "notification.changed", json!({})).await?;
    }
    Ok(())
}

/// The work is called off: its question goes with it, and her Mitteilung is done.
pub(crate) async fn withdraw(tx: &mut RequestTransaction, work: &str) -> Result<(), ApiError> {
    let ids: Vec<Uuid> = sqlx::query_scalar(
        "DELETE FROM service_questions WHERE user_id=lumen_uid() AND work=$1 RETURNING id",
    )
    .bind(work)
    .fetch_all(tx.connection())
    .await?;
    for id in ids {
        settled(tx, id).await?;
    }
    Ok(())
}

/// Asked before a call is made. `Some` is her answer that goes with it (the row and its card), `None` that nothing is
/// in the way. An error means the call does not leave: asked and not yet answered, declined, or too late.
pub(crate) async fn before(
    mut tx: RequestTransaction,
    service: Uuid,
    work: &str,
    call: &str,
) -> Result<Option<(Uuid, Value)>, ApiError> {
    let row: Option<(Uuid, String, SqlJson<Value>, bool)> = sqlx::query_as("SELECT id,state,card,expires<=clock_timestamp() FROM service_questions WHERE user_id=lumen_uid() AND service_id=$1 AND work=$2 AND call=$3 FOR UPDATE")
        .bind(service)
        .bind(work)
        .bind(call)
        .fetch_optional(tx.connection())
        .await?;
    let Some((id, state, card, expired)) = row else {
        tx.commit().await?;
        return Ok(None);
    };
    let found = match (expired, state.as_str()) {
        (false, "answered") => Ok(Some((id, card.0))),
        (false, "open") => {
            raise(view(id, &card.0));
            Err(ASKED)
        }
        _ => {
            sqlx::query("DELETE FROM service_questions WHERE id=$1 AND user_id=lumen_uid()")
                .bind(id)
                .execute(tx.connection())
                .await?;
            settled(&mut tx, id).await?;
            // For her click an old question is simply gone; background work hears once what became of it.
            match (work.is_empty(), expired) {
                (true, _) => Ok(None),
                (false, true) => Err(EXPIRED),
                (false, false) => Err(DECLINED),
            }
        }
    };
    tx.commit().await?;
    found
}

/// Takes her answer for the one call that is about to leave: two calls never share it.
pub(crate) async fn take(mut tx: RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    let taken = sqlx::query("DELETE FROM service_questions WHERE id=$1 AND user_id=lumen_uid() AND state='answered' AND expires>clock_timestamp()")
        .bind(id)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if taken != 1 {
        return Err(RUNNING);
    }
    Ok(tx.commit().await?)
}

/// What the service asked instead of doing the call, and what she had answered of this call before.
pub(crate) struct Asked {
    pub question: Question,
    pub before: Vec<Value>,
    pub again: bool,
}

/// Keeps the question and tells her. Always an error: that of the call, which did nothing.
pub(crate) async fn keep(
    tx: RequestTransaction,
    service: &Value,
    work: &str,
    call: &str,
    tool: &str,
    arguments: &Value,
    asked: Asked,
) -> ApiError {
    match store(tx, service, work, call, tool, arguments, asked).await {
        Ok(()) => ASKED,
        Err(error) => error,
    }
}

async fn store(
    mut tx: RequestTransaction,
    service: &Value,
    work: &str,
    call: &str,
    tool: &str,
    arguments: &Value,
    asked: Asked,
) -> Result<(), ApiError> {
    let english = crate::english::chosen(&mut tx).await?;
    let title = service["title"].as_str().unwrap_or("");
    let service = service["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let mut card = mcp_questions::card(
        english,
        title,
        tool,
        arguments,
        &asked.question,
        asked.again,
        asked.before,
    )?;
    // The words of a run: this card belongs to none.
    if let Some(card) = card.as_object_mut() {
        card.remove("notice");
        card.remove("outcome");
    }
    // Ones nobody came back for (the work was changed or withdrawn): their Mitteilung is done too.
    let gone: Vec<Uuid> = sqlx::query_scalar("DELETE FROM service_questions WHERE user_id=lumen_uid() AND expires<now()-interval '1 day' RETURNING id")
        .fetch_all(tx.connection())
        .await?;
    for id in gone {
        settled(&mut tx, id).await?;
    }
    let expires = Timestamp::now()
        .checked_add(SignedDuration::from_hours(24 * i64::from(RUN_WAITS_DAYS)))
        .map_err(|_| invalid())?;
    let new: Option<Uuid> = sqlx::query_scalar("INSERT INTO service_questions(user_id,service_id,work,call,card,expires) VALUES(lumen_uid(),$1,$2,$3,$4,$5::text::timestamptz) ON CONFLICT(user_id,service_id,work,call) DO NOTHING RETURNING id")
        .bind(service)
        .bind(work)
        .bind(call)
        .bind(SqlJson(&card))
        .bind(expires.to_string())
        .fetch_optional(tx.connection())
        .await?;
    let shown = match new {
        Some(id) => {
            if !work.is_empty() {
                tell(&mut tx, id, title, expires).await?;
            }
            view(id, &card)
        }
        // The same call ran into it a moment ago: one question, one Mitteilung.
        None => {
            let (id, card): (Uuid, SqlJson<Value>) = sqlx::query_as("SELECT id,card FROM service_questions WHERE user_id=lumen_uid() AND service_id=$1 AND work=$2 AND call=$3")
                .bind(service)
                .bind(work)
                .bind(call)
                .fetch_one(tx.connection())
                .await?;
            view(id, &card.0)
        }
    };
    tx.commit().await?;
    raise(shown);
    Ok(())
}

/// The Mitteilung of background work that waits; a click on it opens the card.
async fn tell(
    tx: &mut RequestTransaction,
    id: Uuid,
    service: &str,
    expires: Timestamp,
) -> Result<(), ApiError> {
    let now = Timestamp::now();
    let delivery = notification_delivery::settings(tx)
        .await?
        .for_her("decision");
    let zone = TimeZone::get(delivery.zone()).unwrap_or(TimeZone::UTC);
    let body = format!(
        "Lumen wartet auf deine Antwort, bevor es weitermacht. Ohne sie bleibt der Aufruf aus. Offen bis {}.",
        expires
            .to_zoned_datetime(zone)
            .strftime("%d.%m.%Y um %H:%M")
    );
    notification_delivery::publish(
        tx,
        Notice {
            task_id: None,
            title: &format!("„{service}“ fragt nach"),
            body: &body,
            kind: "decision",
            key: &key(id),
            origin: json!({"kind":"service_question","id":id}),
            attention: true,
            proactive: false,
            // In the list at once, for the work waits for her answer; the push waits for the end of her quiet hours.
            visible: now,
        },
        &delivery,
    )
    .await?;
    Ok(())
}

/// An open question of hers, for the page that opens it from the Mitteilung.
pub(crate) async fn show(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    let card: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT card FROM service_questions WHERE id=$1 AND user_id=lumen_uid() AND state='open' AND expires>clock_timestamp()")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(view(id, &card.ok_or(CLOSED)?.0)))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Reply {
    allow: bool,
    /// What she filled in, one object per form of the question.
    values: Option<Value>,
}

/// Her answer. It runs nothing by itself: the same call is made again and takes it along (`before`).
pub(crate) async fn reply(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(reply): Json<Reply>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::POST, Scope::Profile).await?;
    // Her yes is hers, as on every card (`task_approvals::needs_key`).
    crate::task_approvals::needs_key(&mut tx).await?;
    let row: Option<(String, SqlJson<Value>)> = sqlx::query_as("SELECT work,card FROM service_questions WHERE id=$1 AND user_id=lumen_uid() AND state='open' AND expires>clock_timestamp() FOR UPDATE")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let (work, card) = row.ok_or(CLOSED)?;
    let state = if reply.allow {
        let values = reply.values.unwrap_or(Value::Null);
        let contents = mcp_questions::answers(&card.0["question"], &values)?;
        // Her page repeats a click at once: an answer it never took does not wait for days.
        sqlx::query("UPDATE service_questions SET state='answered',card=card||jsonb_build_object('answer',$2::jsonb),expires=CASE WHEN work='' THEN least(expires,clock_timestamp()+interval '10 minutes') ELSE expires END WHERE id=$1 AND user_id=lumen_uid()")
            .bind(id)
            .bind(SqlJson(contents))
            .execute(tx.connection())
            .await?;
        "answered"
    } else {
        // Background work has to hear of it; a click is simply over.
        sqlx::query(if work.is_empty() {
            "DELETE FROM service_questions WHERE id=$1 AND user_id=lumen_uid()"
        } else {
            "UPDATE service_questions SET state='declined' WHERE id=$1 AND user_id=lumen_uid()"
        })
        .bind(id)
        .execute(tx.connection())
        .await?;
        "declined"
    };
    settled(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(json!({"state":state})))
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::{Router, body::Body, routing::post};
    use tower_service::Service;

    #[tokio::test]
    async fn the_answer_to_a_request_that_ran_into_a_question_carries_its_card() {
        let mut router = Router::new()
            .route(
                "/asked",
                post(|| async {
                    raise(json!({"id":"q"}));
                    Err::<(), _>(ASKED)
                }),
            )
            // An app that handles the question itself answers as it likes.
            .route(
                "/handled",
                post(|| async {
                    raise(json!({"id":"q"}));
                    "fine"
                }),
            )
            .layer(axum::middleware::from_fn(carry));
        for (path, status, body) in [
            (
                "/asked",
                428,
                json!({"detail":ASKED.1,"question":{"id":"q"}}),
            ),
            ("/handled", 200, Value::Null),
        ] {
            let request = Request::builder()
                .method("POST")
                .uri(path)
                .body(Body::empty())
                .unwrap();
            let response = router.call(request).await.unwrap();
            assert_eq!(response.status(), status);
            let bytes = axum::body::to_bytes(response.into_body(), 4096)
                .await
                .unwrap();
            assert_eq!(serde_json::from_slice(&bytes).unwrap_or(Value::Null), body);
        }
    }
}
