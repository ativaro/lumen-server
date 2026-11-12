//! The paired MCP transport calls the same native handlers as the HTTP bridge.
use crate::{
    access::Database,
    api::{ApiError, invalid},
};
use axum::{
    body::{Body, to_bytes},
    extract::{Path, State},
    http::{HeaderMap, HeaderValue, Request, Uri},
    response::IntoResponse,
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{Read, Write};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Method {
    Submit,
    Task,
    Cancel,
    Complete,
    OpenArtifact,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Input {
    parent: i32,
    bearer: String,
    method: Method,
    arguments: Value,
}
fn identity(args: &mut Value) -> Result<String, ApiError> {
    let id: Uuid = serde_json::from_value(
        args.as_object_mut()
            .ok_or_else(invalid)?
            .remove("task_id")
            .ok_or_else(invalid)?,
    )
    .map_err(|_| invalid())?;
    Ok(id.to_string())
}
pub(crate) async fn execute(db: &Database, mut input: Input) -> Result<Value, ApiError> {
    if !(32..=512).contains(&input.bearer.len()) {
        return Err(invalid());
    }
    let mut headers = HeaderMap::new();
    headers.insert(
        "authorization",
        HeaderValue::from_str(&format!("Bearer {}", input.bearer)).map_err(|_| invalid())?,
    );
    headers.insert("content-type", HeaderValue::from_static("application/json"));
    if matches!(input.method, Method::OpenArtifact) {
        return crate::desktop_artifact::paired(db, &headers, input.arguments).await;
    }
    let response = match input.method {
        Method::OpenArtifact => unreachable!(),
        Method::Submit | Method::Complete => {
            let (path, id) = if matches!(input.method, Method::Submit) {
                ("/bridge/tasks".to_owned(), String::new())
            } else {
                let id = identity(&mut input.arguments)?;
                (format!("/bridge/tasks/{id}/complete"), id)
            };
            let mut request = Request::builder()
                .method("POST")
                .uri(path)
                .body(Body::from(
                    serde_json::to_vec(&input.arguments).map_err(|_| invalid())?,
                ))
                .map_err(|_| invalid())?;
            *request.headers_mut() = headers;
            if matches!(input.method, Method::Submit) {
                crate::task_create::create(State(db.clone()), request).await?
            } else {
                crate::task_device::change(State(db.clone()), Path(id), request)
                    .await?
                    .into_response()
            }
        }
        Method::Task | Method::Cancel => {
            let id = identity(&mut input.arguments)?;
            if input.arguments != json!({}) {
                return Err(invalid());
            }
            let cancel = matches!(input.method, Method::Cancel);
            let uri: Uri = format!("/bridge/tasks/{id}{}", if cancel { "/cancel" } else { "" })
                .parse()
                .map_err(|_| invalid())?;
            if cancel {
                crate::task_control::change(State(db.clone()), Path(id), uri, headers)
                    .await?
                    .into_response()
            } else {
                crate::task_api::details(State(db.clone()), Path(id), uri, headers)
                    .await?
                    .into_response()
            }
        }
    };
    let status = response.status();
    let raw = to_bytes(response.into_body(), 2 * 1024 * 1024)
        .await
        .map_err(|_| invalid())?;
    let value: Value = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    if status.is_success() {
        Ok(value)
    } else {
        Err(ApiError(
            status,
            "Die Anfrage konnte nicht ausgeführt werden.",
        ))
    }
}
pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut raw = Vec::new();
    std::io::stdin()
        .take(256 * 1024 + 1)
        .read_to_end(&mut raw)?;
    let result = async {
        if raw.len() > 256 * 1024 {
            return Err(invalid());
        }
        let input: Input = serde_json::from_slice(&raw).map_err(|_| invalid())?;
        if rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(input.parent) {
            return Err(invalid());
        }
        let db = Database::connect(
            &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
            &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
        )
        .await?;
        let result = execute(&db, input).await;
        db.close().await;
        result
    }
    .await;
    let response = match result {
        Ok(value) => json!({"result":value}),
        Err(e) => json!({"status":e.0.as_u16(),"detail":e.1}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&response)?)?;
    Ok(())
}
