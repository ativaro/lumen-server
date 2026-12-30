//! One call of a tool of a service the person connected, for Lumen's apps and for the house (`acts_house`).
//!
//! An app names the person and her connection, and calls the service's tools by name:
//!
//! ```ignore
//! let mut service = service_client::connect(&db, user, connection).await?; // one per piece of work
//! let answer = service.ask("list_events", json!({"pageSize":50})).await?;
//! ```
//!
//! Address, sign-in and renewal are the connection's, and the connection is read again all through every exchange:
//! switched off, changed or removed, the call ends. Nothing is ever sent twice. Hold no database transaction open
//! meanwhile. Works in the API process and in the worker; a connection from Lumen Vault only in the API process, and
//! only while the person's grant for this session lasts.
//!
//! Errors of `connect` mean that nothing was sent: 404 the connection is gone; 409 it is off or was changed, or the
//! person has to sign in again (the text says which); 403 the target or the sign-in is refused; 429 busy; 502 the
//! service is unreachable. `ask` answers `Failed`: with `unclear` the call may have been carried out, so a change is
//! never repeated; without it nothing happened. 422 is the service's refusal in its own words (also a request it did
//! not take, JSON-RPC -32602 to -32600), or arguments that are no object; its other JSON-RPC errors are 502 with its
//! words. An HTTP error of the service keeps its status (401 reads 403, 404 reads 409).
//!
//! A service may ask the person before it does something (MCP elicitation). An app's call then does nothing and fails
//! with `service_questions::ASKED`; the same call made again takes her answer with it. An app lets that error through
//! and, where nobody waits for it, names its work first (`background`): see `service_questions`.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, carried, invalid},
    mcp_client::{self, Client},
    mcp_frames, mcp_grants as grants, mcp_questions, mcp_sessions,
    mcp_transport::{Authority, Credential, Passed},
    service_config, service_questions,
};
use axum::http::{HeaderMap, HeaderName, HeaderValue, StatusCode};
use futures_util::future::BoxFuture;
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    sync::{
        Arc, Mutex, MutexGuard,
        atomic::{AtomicBool, Ordering},
    },
};
use uuid::Uuid;

/// What an app may send or get back in one exchange. A mail with 25 MB of attachments is about 34 MB in a call; the
/// bounds of the model's calls (16,000 characters in, 30,000 out, 1 MiB an exchange) do not hold here.
pub(crate) const APP_LIMIT: usize = 40 * 1024 * 1024;

const GONE: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Dienstverbindung gibt es nicht mehr.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Dienstverbindung ist ausgeschaltet oder wurde inzwischen geändert.",
);

/// The connections, each with its revision, that spoke the newest protocol when last asked: a further read asks for no
/// discovery first (`reader`).
static MODERN: Mutex<BTreeMap<Uuid, i64>> = Mutex::new(BTreeMap::new());

/// The connection as it stands, in a fresh transaction: transaction, row, configuration. With the id and revision a
/// call began with, it is still that one.
pub(crate) type Current = Arc<
    dyn Fn(
            Option<(Uuid, i64)>,
        ) -> BoxFuture<'static, Result<(RequestTransaction, Value, Value), ApiError>>
        + Send
        + Sync,
>;

struct Gate {
    db: Database,
    current: Current,
    id: Uuid,
    revision: i64,
    nonce: Option<Uuid>,
    app: bool,
    /// An app asks, and not in a tool of a run.
    person: bool,
    signed_in: bool,
    selected: Mutex<Option<String>>,
    /// Her answer that goes with the chosen call: the row that keeps it and the card she answered.
    answered: Mutex<Option<(Uuid, Value)>>,
    /// What the service asked instead of doing the chosen call; `Some(None)`: something no card can show.
    asked: Mutex<Option<Option<service_questions::Asked>>>,
    /// What already went back on this exchange (a service on the stream asks again).
    given: Mutex<Vec<Value>>,
    /// The chosen call left for the service.
    sent: AtomicBool,
    /// The connection was no longer allowed at some point of the call.
    lost: AtomicBool,
}
fn held<T>(value: &Mutex<T>) -> MutexGuard<'_, T> {
    value.lock().unwrap_or_else(|e| e.into_inner())
}
impl Gate {
    /// A transaction of the person, the connection still as it was.
    async fn transaction(&self) -> Result<RequestTransaction, ApiError> {
        Ok((self.current)(Some((self.id, self.revision))).await?.0)
    }
    async fn verify(&self) -> Result<(), ApiError> {
        // Asked again where the database is short a moment: an open call is not ended for that.
        crate::acts::again(move || async move {
            let (tx, _, cfg) = (self.current)(Some((self.id, self.revision))).await?;
            tx.commit().await?;
            if let Some(nonce) = self.nonce {
                if grants::live(&self.db, self.id, self.revision).await?.nonce != nonce {
                    return Err(grants::ended());
                }
            } else if cfg["vault_ref"].is_object() {
                return Err(grants::ended());
            }
            Ok(())
        })
        .await
    }
}
impl Authority for Gate {
    fn check(&self) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async move {
            let result = self.verify().await;
            if result.is_err() {
                self.lost.store(true, Ordering::SeqCst);
            }
            result
        })
    }
    fn start(&self, request: Value) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async move {
            let selected = held(&self.selected).clone();
            if selected.is_none() || request["params"]["name"].as_str() != selected.as_deref() {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Nur das gewählte Werkzeug des Dienstes ist freigegeben.",
                ));
            }
            self.check().await?;
            let answer = held(&self.answered).as_ref().map(|(row, _)| *row);
            if let Some(row) = answer {
                service_questions::take(self.transaction().await?, row).await?;
            }
            self.sent.store(true, Ordering::SeqCst);
            Ok(())
        })
    }
    fn accept(&self, _: Value) -> BoxFuture<'_, Result<bool, ApiError>> {
        Box::pin(async { Ok(false) })
    }
    fn finish(&self) -> BoxFuture<'_, ()> {
        Box::pin(async {})
    }
    fn outgoing(&self, mut payload: Value) -> BoxFuture<'_, Result<Option<Value>, ApiError>> {
        Box::pin(async move {
            // The house hears no question: nobody there could answer it.
            if !self.app {
                return Ok(None);
            }
            let mut changed = crate::mcp_tasks::capable(&mut payload, true);
            // Protocol 2026-07-28: her answer and the state of the question go with the repeated call.
            let answered = held(&self.answered).as_ref().map(|(_, card)| card.clone());
            if payload["method"] == "tools/call"
                && let Some(card) = answered
                && card["question"]["stream"] != true
            {
                let retry = mcp_questions::retry(&card["question"], &card["answer"])?;
                payload["params"]
                    .as_object_mut()
                    .ok_or_else(invalid)?
                    .extend(retry);
                changed = true;
            }
            Ok(changed.then_some(payload))
        })
    }
    fn pass(&self, response: Value) -> BoxFuture<'_, Result<Passed, ApiError>> {
        Box::pin(async move {
            if !self.app || !mcp_questions::asks(&response) {
                return Ok(Passed::On);
            }
            let asked = match mcp_questions::read(&response) {
                Ok(question) => {
                    let answered = held(&self.answered).as_ref().map(|(_, card)| card.clone());
                    match mcp_questions::known(answered.as_ref(), &question, &mut held(&self.given))
                    {
                        mcp_questions::Known::Give(message) => return Ok(Passed::Answer(message)),
                        mcp_questions::Known::Ask { before, again } => {
                            Some(service_questions::Asked {
                                question,
                                before,
                                again,
                            })
                        }
                    }
                }
                Err(_) => None,
            };
            *held(&self.asked) = Some(asked);
            // The exchange ends here; the client reads nothing into this.
            Ok(Passed::End(
                json!({"error":{"code":-32603,"message":"Lumen asks the person first."}}),
            ))
        })
    }
    fn limit(&self) -> usize {
        if self.app {
            APP_LIMIT
        } else {
            mcp_frames::LIMIT
        }
    }
    fn secret_address(&self) -> bool {
        !(self.app && self.signed_in)
    }
    fn tells_why(&self) -> bool {
        self.person
    }
}

/// An initialized client of one connection.
pub struct Service {
    pub(crate) row: Value,
    client: Client,
    gate: Arc<Gate>,
    /// The app's work that goes on without her (`background`); empty for her click.
    work: String,
    /// `quiet`: a question of the service is not put to her.
    quiet: bool,
}

/// What a tool answered an app: its structured content, if it has one, and every content block as it came.
#[derive(Debug)]
pub(crate) struct Answer {
    pub(crate) data: Option<Value>,
    pub(crate) content: Vec<Value>,
}
impl Answer {
    pub(crate) fn text(&self) -> String {
        self.content
            .iter()
            .filter_map(|block| block["text"].as_str())
            .collect::<Vec<_>>()
            .join("\n\n")
    }
}

/// An app's call that did not answer. `unclear`: it may have been carried out.
pub(crate) struct Failed {
    pub(crate) error: ApiError,
    pub(crate) unclear: bool,
}
impl From<Failed> for ApiError {
    fn from(failed: Failed) -> Self {
        failed.error
    }
}

fn answer(mut result: Value) -> Result<Answer, ApiError> {
    let content = match result["content"].take() {
        Value::Array(content) => content,
        _ => return Err(mcp_client::unavailable()),
    };
    let answer = Answer {
        data: result.get_mut("structuredContent").map(Value::take),
        content,
    };
    if result.get("isError").is_some_and(|v| v != false) {
        let text = answer.text().trim().chars().take(2000).collect::<String>();
        return Err(carried(
            StatusCode::UNPROCESSABLE_ENTITY,
            &text,
            "Der Dienst hat den Aufruf abgelehnt.",
        ));
    }
    if result.get("resultType").is_some_and(|v| v != "complete") {
        return Err(mcp_client::unavailable());
    }
    Ok(answer)
}

/// A JSON-RPC error, in the service's words. -32602 to -32600: it did not take the request, so nothing ran.
fn protocol_error(error: &Value) -> ApiError {
    let refused = matches!(error["code"].as_i64(), Some(-32602..=-32600));
    carried(
        if refused {
            StatusCode::UNPROCESSABLE_ENTITY
        } else {
            StatusCode::BAD_GATEWAY
        },
        error["message"].as_str().unwrap_or_default(),
        "Der Dienst hat den Aufruf abgelehnt.",
    )
}

impl Service {
    fn select(&self, name: Option<&str>) {
        *held(&self.gate.selected) = name.map(str::to_owned);
        *held(&self.gate.answered) = None;
        *held(&self.gate.asked) = None;
        held(&self.gate.given).clear();
        self.gate.sent.store(false, Ordering::SeqCst);
        self.gate.lost.store(false, Ordering::SeqCst);
    }

    /// Every tool the service offers, with its annotations. A call by name needs no list.
    pub async fn tools(&mut self) -> Result<Vec<Value>, ApiError> {
        self.client.catalogue().await
    }

    /// This is work of an app that goes on without her, not her click: `work` names it, the same every time it is tried.
    /// A question of the service then reaches her as a Mitteilung (`service_questions`).
    pub(crate) fn background(&mut self, work: &str) {
        self.work = work.to_owned();
    }

    /// This reads something she has not asked for yet: a question of the service ends the call and reaches nobody.
    pub(crate) fn quiet(&mut self) {
        self.quiet = true;
    }

    async fn discover(&mut self) -> Result<(), ApiError> {
        self.client.initialize().await?;
        if self.client.modern() {
            held(&MODERN).insert(self.gate.id, self.gate.revision);
        }
        Ok(())
    }

    /// An app's call of the tool `name`.
    pub(crate) async fn ask(&mut self, name: &str, arguments: Value) -> Result<Answer, Failed> {
        let unsent = |error| Failed {
            error,
            unclear: false,
        };
        if !arguments.is_object() {
            return Err(unsent(invalid()));
        }
        let call = service_questions::call(self.gate.revision, name, &arguments).map_err(unsent)?;
        let tx = self.gate.transaction().await.map_err(unsent)?;
        let answered = service_questions::before(tx, self.gate.id, &self.work, &call)
            .await
            .map_err(unsent)?;
        self.select(Some(name));
        *held(&self.gate.answered) = answered;
        // For the card, should the service ask.
        let shown = arguments.clone();
        let result = self.client.invoke(&Value::from(name), arguments).await;
        if !matches!(result, Ok(Ok(_))) {
            held(&MODERN).remove(&self.gate.id);
        }
        let asked = held(&self.gate.asked).take();
        if let Some(asked) = asked {
            // It asked instead of doing it: nothing was carried out.
            return Err(unsent(match asked {
                Some(_) if self.quiet => service_questions::UNSHOWABLE,
                None => service_questions::UNSHOWABLE,
                Some(asked) => match self.gate.transaction().await {
                    Ok(tx) => {
                        service_questions::keep(
                            tx, &self.row, &self.work, &call, name, &shown, asked,
                        )
                        .await
                    }
                    Err(error) => error,
                },
            }));
        }
        let result = match result {
            Ok(Ok(result)) => answer(result),
            Ok(Err(error)) => Err(protocol_error(&error)),
            Err(error) => Err(error),
        };
        result.map_err(|error| Failed {
            // The service's own refusal (a 4xx, or an answer that says so) changed nothing. A connection that
            // ended under the call says nothing about what the service did.
            unclear: self.gate.sent.load(Ordering::SeqCst)
                && (self.gate.lost.load(Ordering::SeqCst) || error.0.is_server_error()),
            error,
        })
    }

    /// The model's call of a listed tool: arguments checked against its schema, the answer a bounded text.
    pub(crate) async fn call(
        &mut self,
        tool: &Value,
        arguments: Value,
    ) -> Result<String, ApiError> {
        self.select(tool["name"].as_str());
        self.client.call(tool, arguments).await
    }

    /// Whether the connection may still be used.
    pub(crate) async fn check(&self) -> Result<(), ApiError> {
        self.gate.check().await
    }
}

/// The connection `id` of `user`: on and with an allowed target. Whether runs get its tools (`allow_tools`) is another
/// matter: an app's connection needs that switch only where she wants both.
async fn usable(
    tx: &mut RequestTransaction,
    id: Uuid,
    expected: Option<(Uuid, i64)>,
) -> Result<(Value, Value), ApiError> {
    let (row, cfg) = grants::service(tx, id, false).await.map_err(|error| {
        if error.0 == StatusCode::NOT_FOUND {
            GONE
        } else {
            error
        }
    })?;
    if cfg["enabled"] != true || expected.is_some_and(|(_, revision)| row["revision"] != revision) {
        return Err(CHANGED);
    }
    service_config::approved(tx, row["origin"].as_str().ok_or_else(invalid)?).await?;
    Ok((row, cfg))
}

/// The connection `service` of `user`, for one piece of work of an app. The app has checked that the person may use
/// it here; the service's sign-in is renewed now if it has to be, so a `Service` is not kept for later.
pub async fn connect(db: &Database, user: Uuid, service: Uuid) -> Result<Service, ApiError> {
    open(db, owned(db, user, service), true).await
}

/// `connect` for work that only reads: a service known to speak the newest protocol is not asked again what it speaks.
/// Not for a change: an outage that ends `connect` says that nothing was sent, one that ends the call does not.
pub(crate) async fn reader(db: &Database, user: Uuid, service: Uuid) -> Result<Service, ApiError> {
    let mut service = prepare(db, owned(db, user, service), true).await?;
    let known = held(&MODERN).get(&service.gate.id) == Some(&service.gate.revision);
    if !known {
        service.discover().await?;
    }
    Ok(service)
}

fn owned(db: &Database, user: Uuid, service: Uuid) -> Current {
    let owned = db.clone();
    Arc::new(move |expected| {
        let db = owned.clone();
        Box::pin(async move {
            let mut tx = db.mcp_actor(user).await?;
            let (row, cfg) = usable(&mut tx, service, expected).await?;
            Ok((tx, row, cfg))
        })
    })
}

/// An initialized client of the connection `current` reads; `app` chooses an app's bounds over the model's.
pub(crate) async fn open(db: &Database, current: Current, app: bool) -> Result<Service, ApiError> {
    let mut service = prepare(db, current, app).await?;
    service.discover().await?;
    Ok(service)
}

async fn prepare(db: &Database, current: Current, app: bool) -> Result<Service, ApiError> {
    let (tx, row, cfg) = current(None).await?;
    tx.commit().await?;
    let id = row["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let revision = row["revision"].as_i64().ok_or_else(invalid)?;
    let gate = |nonce| {
        Arc::new(Gate {
            db: db.clone(),
            current: current.clone(),
            id,
            revision,
            nonce,
            app,
            person: app && crate::mail_folders::IN_TOOL_RUN.try_with(|_| ()).is_err(),
            signed_in: cfg["oauth"] == true,
            selected: Mutex::new(None),
            answered: Mutex::new(None),
            asked: Mutex::new(None),
            given: Mutex::new(Vec::new()),
            sent: AtomicBool::new(false),
            lost: AtomicBool::new(false),
        })
    };
    let mut headers = HeaderMap::new();
    let bearer =
        |token: &str| HeaderValue::from_str(&format!("Bearer {token}")).map_err(|_| invalid());
    let (url, secrets, nonce, grant) = if cfg["vault_ref"].is_object() {
        let grant = grants::live(db, id, revision).await?;
        headers.insert("authorization", bearer(&grant.token)?);
        (
            grant.url.clone(),
            vec![grant.token.clone()],
            Some(grant.nonce),
            grant.nonce.to_string(),
        )
    } else {
        if cfg["oauth"] == true {
            let token =
                crate::mcp_oauth_tokens::ensure(id, || current(Some((id, revision))), gate(None))
                    .await?;
            headers.insert("authorization", bearer(&token)?);
        } else {
            for (name, value) in cfg["headers"].as_object().ok_or_else(invalid)? {
                headers.append(
                    HeaderName::from_bytes(name.as_bytes()).map_err(|_| invalid())?,
                    HeaderValue::from_str(value.as_str().ok_or_else(invalid)?)
                        .map_err(|_| invalid())?,
                );
            }
        }
        (
            cfg["url"].as_str().ok_or_else(invalid)?.to_owned(),
            vec![],
            None,
            format!("stored:{id}:{revision}"),
        )
    };
    let gate = gate(nonce);
    let credential = Credential {
        url,
        origin: row["origin"].as_str().ok_or_else(invalid)?.to_owned(),
        plaintext: cfg["allow_plaintext"] == true,
        headers,
        secrets,
        scope: mcp_sessions::Scope {
            grant,
            task: format!("call:{id}:{}", Uuid::new_v4()),
        },
        authority: gate.clone(),
        program: None,
    };
    // The model's calls share the handles and their bounds per connection. An app's client keeps its own: it may
    // call often, and a service that ends no session must not use that room up.
    let sessions = if app {
        Default::default()
    } else {
        grants::hub().sessions.clone()
    };
    Ok(Service {
        row,
        client: Client::new(credential, sessions),
        gate,
        work: String::new(),
        quiet: false,
    })
}

/// The test seam of debug builds: an app's work in a process of its own, as the worker is one. Reads
/// `{"user","service","work","calls":[{"tool","arguments"}]}` (`work` only for background work) and prints one result
/// per call, with the card where the service asked.
#[cfg(debug_assertions)]
pub async fn seam() -> Result<(), Box<dyn std::error::Error>> {
    let request: Value = serde_json::from_reader(std::io::stdin().lock())?;
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL")?,
        &std::env::var("LUMEN_ORIGIN")?,
    )
    .await
    .map_err(|_| "database")?;
    let id = |key: &str| request[key].as_str().unwrap_or("").parse::<Uuid>();
    let failed = |error: &ApiError| serde_json::json!({"status":error.0.as_u16(),"detail":error.1});
    let reply = match connect(&db, id("user")?, id("service")?).await {
        Err(error) => failed(&error),
        Ok(mut service) => {
            if let Some(work) = request["work"].as_str() {
                service.background(work);
            }
            let mut results = Vec::new();
            for call in request["calls"].as_array().ok_or("calls")? {
                let name = call["tool"].as_str().ok_or("tool")?;
                let asked = service_questions::raised(service.ask(name, call["arguments"].clone()));
                let (outcome, card) = asked.await;
                results.push(match outcome {
                    Ok(answer) => serde_json::json!({"text":answer.text(),"data":answer.data}),
                    Err(Failed { error, unclear }) => {
                        let mut value = failed(&error);
                        value["unclear"] = unclear.into();
                        if let Some(card) = card {
                            value["question"] = card;
                        }
                        value
                    }
                });
            }
            serde_json::json!({ "results": results })
        }
    };
    println!("{reply}");
    db.close().await;
    Ok(())
}
