//! Operator-only build target management; project/device grants cannot register execution hosts.
//! The code runtime owns the encrypted target registry; this module only authorizes and relays.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::ApiError,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::{IntoResponse, Response},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use uuid::Uuid;

const INVALID: &str =
    "Ungültige Einrichtungsdaten. Keine privaten Schlüssel oder Passwörter eintragen.";
const CREATE: [&str; 7] = [
    "title", "owner", "hostname", "port", "user", "root", "host_key",
];

fn invalid() -> ApiError {
    ApiError(StatusCode::UNPROCESSABLE_ENTITY, INVALID)
}

/// Same private capability as the Python callers: never the server's master key.
pub(crate) fn runtime_token() -> String {
    if let Ok(value) = std::env::var("LUMEN_CODE_RUNTIME_TOKEN")
        && !value.is_empty()
    {
        return value;
    }
    let path = std::env::var_os("LUMEN_CODE_RUNTIME_TOKEN_FILE").map_or_else(
        || {
            std::path::PathBuf::from(
                std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()),
            )
            .join("code-runtime/token")
        },
        Into::into,
    );
    std::fs::read_to_string(path)
        .map(|value| value.trim().to_owned())
        .unwrap_or_default()
}

/// The runtime shares the API network namespace; only a loopback HTTP override exists for tests.
fn runtime_base() -> String {
    std::env::var("LUMEN_CODE_RUNTIME_URL")
        .ok()
        .filter(|value| value.starts_with("http://127.0.0.1:"))
        .unwrap_or_else(|| "http://127.0.0.1:8033".into())
}

fn detail(status: StatusCode, detail: &str) -> Response {
    (
        status,
        [("cache-control", "no-store")],
        Json(json!({ "detail": detail })),
    )
        .into_response()
}

async fn runtime(
    method: Method,
    path: &str,
    value: Option<&Value>,
) -> Result<Value, Box<Response>> {
    let token = runtime_token();
    if token.len() < 32 {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet.",
        )
        .into_response()
        .into());
    }
    let unreachable = || {
        ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die Code-Laufzeit ist nicht erreichbar.",
        )
        .into_response()
        .into()
    };
    let client = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(25))
        .build()
        .map_err(|_| unreachable())?;
    let mut request = client
        .request(method, format!("{}/ssh-targets{path}", runtime_base()))
        .bearer_auth(token);
    if let Some(value) = value {
        request = request
            .header("content-type", "application/json")
            .body(value.to_string());
    }
    let response = request.send().await.map_err(|_| unreachable())?;
    let status = response.status();
    let body = response.bytes().await.map_err(|_| unreachable())?;
    let value: Option<Value> = serde_json::from_slice(&body).ok();
    if !status.is_success() {
        let text = value
            .as_ref()
            .and_then(|v| v["detail"].as_str())
            .unwrap_or("Der Buildrechner konnte nicht verwaltet werden.");
        return Err(detail(status, text).into());
    }
    value.ok_or_else(unreachable)
}

async fn operator(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin(headers, method, Scope::Profile).await?;
    if !tx.session.admin {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur für die Serververwaltung.",
        ));
    }
    if tx.session.device != Device::Browser {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur für die angemeldete Serververwaltung.",
        ));
    }
    Ok(tx)
}

/// Operator reads of other accounts are an explicit administrative query outside the user role.
async fn active(tx: &mut RequestTransaction, owner: &str) -> Result<bool, ApiError> {
    let Ok(owner) = owner.parse::<Uuid>() else {
        return Ok(false);
    };
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let found: Option<Uuid> =
        sqlx::query_scalar("SELECT id FROM users WHERE id=$1 AND active FOR SHARE")
            .bind(owner)
            .fetch_optional(tx.connection())
            .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(found.is_some())
}

pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = operator(&db, &headers, &Method::GET).await?;
    let mut result = match runtime(Method::GET, "", None).await {
        Ok(value) => value,
        Err(response) => return Ok(*response),
    };
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let owners: SqlJson<Value> = sqlx::query_scalar("SELECT coalesce(jsonb_agg(jsonb_build_object('id',id,'name',name,'email',email) ORDER BY name,id),'[]') FROM (SELECT id,name,email FROM users WHERE active ORDER BY name,id LIMIT 1000) u")
        .fetch_one(tx.connection())
        .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    let Some(object) = result.as_object_mut() else {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die Code-Laufzeit ist nicht erreichbar.",
        ));
    };
    object.insert("owners".into(), owners.0);
    Ok(Json(result).into_response())
}

pub(crate) fn valid_program(value: &Value) -> bool {
    let Some(program) = value.as_object() else {
        return false;
    };
    let title = program.get("title").and_then(Value::as_str);
    let command = program.get("command").and_then(Value::as_array);
    program.len() == 2
        && title.is_some_and(|v| (1..=100).contains(&v.chars().count()))
        && command.is_some_and(|args| {
            (1..=32).contains(&args.len())
                && args.iter().all(|arg| {
                    arg.as_str().is_some_and(|v| {
                        !v.is_empty() && !v.contains('\0') && v.chars().count() <= 4096
                    })
                })
        })
}

fn valid_identity(value: &str) -> bool {
    value.strip_prefix("build-").is_some_and(|rest| {
        rest.len() == 24 && rest.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    })
}

/// The checked request body; validation happens before the runtime is contacted.
fn validated(identity: &str, operation: &str, raw: &[u8]) -> Result<Value, ApiError> {
    let mut value: Value = serde_json::from_slice(raw).map_err(|_| invalid())?;
    let object = value.as_object_mut().ok_or_else(invalid)?;
    if identity.is_empty() {
        if object.len() != CREATE.len() || CREATE.iter().any(|key| !object.contains_key(*key)) {
            return Err(invalid());
        }
        let owner = object["owner"]
            .as_str()
            .and_then(|v| Uuid::try_parse(v).ok())
            .ok_or_else(invalid)?;
        object.insert("owner".into(), json!(owner.to_string()));
        return Ok(value);
    }
    let browser = operation == "browser";
    if !valid_identity(identity)
        || !matches!(operation, "" | "check" | "activate" | "browser")
        || object.len() != 1 + usize::from(browser)
        || !object["revision"].as_u64().is_some_and(|v| v >= 1)
        || browser
            && !object
                .get("program")
                .is_some_and(|p| p.is_null() || valid_program(p))
    {
        return Err(invalid());
    }
    Ok(value)
}

async fn change(
    db: Database,
    request: Request,
    identity: &str,
    operation: &str,
) -> Result<Response, ApiError> {
    let method = request.method().clone();
    let headers = request.headers().clone();
    operator(&db, &headers, &method).await?.commit().await?;
    let mut raw = Vec::new();
    let mut body = request.into_body().into_data_stream();
    while let Some(chunk) = tokio_stream::StreamExt::next(&mut body).await {
        raw.extend_from_slice(&chunk.map_err(|_| invalid())?);
        if raw.len() > 16384 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Die Einrichtungsdaten sind zu groß.",
            ));
        }
    }
    let value = validated(identity, operation, &raw)?;
    let mut tx = operator(&db, &headers, &method).await?;
    if identity.is_empty() && !active(&mut tx, value["owner"].as_str().unwrap_or("")).await? {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Dieses Lumen-Konto ist nicht aktiv.",
        ));
    }
    if operation == "activate" {
        let listing = match runtime(Method::GET, "", None).await {
            Ok(value) => value,
            Err(response) => return Ok(*response),
        };
        let owner = listing["items"]
            .as_array()
            .and_then(|items| items.iter().find(|row| row["id"] == identity))
            .and_then(|row| row["owner"].as_str())
            .unwrap_or("")
            .to_owned();
        if !active(&mut tx, &owner).await? {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Das zugeordnete Lumen-Konto ist nicht aktiv.",
            ));
        }
    }
    let path = match (identity, operation) {
        ("", _) => String::new(),
        (identity, "") => format!("/{identity}"),
        (identity, operation) => format!("/{identity}/{operation}"),
    };
    let result = match runtime(method.clone(), &path, Some(&value)).await {
        Ok(value) => value,
        Err(response) => return Ok(*response),
    };
    eprintln!(
        "{}",
        json!({"event":"code.build_target.changed","method":method.as_str(),"target":if identity.is_empty(){result["id"].clone()}else{json!(identity)},"actor":tx.session.id})
    );
    tx.commit().await?;
    Ok(Json(result).into_response())
}

pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    change(db, request, "", "").await
}

pub(crate) async fn remove(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Response, ApiError> {
    change(db, request, &identity, "").await
}

pub(crate) async fn operate(
    State(db): State<Database>,
    Path((identity, operation)): Path<(String, String)>,
    request: Request,
) -> Result<Response, ApiError> {
    change(db, request, &identity, &operation).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validation_never_reaches_runtime_with_unexpected_fields() {
        let target = "build-".to_owned() + &"1".repeat(24);
        let program = json!({"title":"Browser","command":["/home/test/browser"]});
        assert!(validated(&target, "activate", br#"{"revision":1}"#).is_ok());
        for raw in [
            r#"{"revision":true}"#,
            r#"{"revision":0}"#,
            r#"{"revision":1.0}"#,
            r#"{"revision":1,"owner":"another"}"#,
            r#"[]"#,
        ] {
            assert!(
                validated(&target, "activate", raw.as_bytes()).is_err(),
                "{raw}"
            );
        }
        assert!(validated("not-a-target", "activate", br#"{"revision":1}"#).is_err());
        assert!(validated(&target, "other", br#"{"revision":1}"#).is_err());
        let browser = json!({"revision":1,"program":program}).to_string();
        assert!(validated(&target, "browser", browser.as_bytes()).is_ok());
        assert!(validated(&target, "browser", br#"{"revision":2,"program":null}"#).is_ok());
        assert!(
            validated(
                &target,
                "browser",
                br#"{"revision":1,"program":{"command":["bad"]}}"#
            )
            .is_err()
        );
        assert!(
            validated(
                &target,
                "browser",
                br#"{"revision":1,"program":{"title":"x","command":[""]}}"#
            )
            .is_err()
        );
        let owner = "00000000-0000-0000-0000-00000000000A";
        let create = json!({"title":"B","owner":owner,"hostname":"h","port":22,"user":"u","root":"/r","host_key":"k"});
        let Ok(checked) = validated("", "", create.to_string().as_bytes()) else {
            panic!("valid creation rejected")
        };
        assert_eq!(checked["owner"], "00000000-0000-0000-0000-00000000000a");
        let mut extra = create.clone();
        extra["private_key"] = json!("synthetic");
        assert!(validated("", "", extra.to_string().as_bytes()).is_err());
        assert!(validated("", "", br#"{"title":"B"}"#).is_err());
    }
}
