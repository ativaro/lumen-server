//! Infrastructure, the settings of one system: how Lumen reaches it, what it is (place, kind) and
//! the standard Lumen grades its three states by. Only the owner, in the browser, changes them.
//!
//! The access of an SSH system is a trust boundary. It changes only by an explicit step of the
//! person: a new address, a new key or a new host key is first made as a pending access in the
//! code runtime, then checked by logging in with it, and only after that check passed does the
//! system use it and is the old access removed. A host key other than the held one is taken only
//! with the fingerprint the person compared (`fingerprint`), never on its own. A web system's
//! certificate is held anew the same way.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    infrastructure_guides as guides,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const NO_SYSTEM: ApiError = ApiError(StatusCode::NOT_FOUND, "System nicht gefunden.");
const LOCKED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Zugang ist gesperrt. Entsperre ihn zuerst.",
);
const OTHER_HOST: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Das System zeigt einen anderen Host-Schlüssel als den festgehaltenen. Halte ihn zuerst neu fest, nach einem Vergleich am System.",
);
const NOT_SHOWN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Host-Schlüssel ist nicht der, den du verglichen hast. Nichts wurde übernommen.",
);

/// The three states of a system and of each part beneath it.
pub(crate) const ASPECTS: [&str; 3] = ["stability", "performance", "security"];
/// The standard of a system until its owner words one: one sentence per state.
const STANDARD: [(&str, &str); 3] = [
    (
        "stability",
        "Wichtig, wenn ein Dienst oder Baustein ausfällt, ein Speicher Fehler meldet oder die letzte Sicherung älter als 2 Tage ist.",
    ),
    (
        "performance",
        "Hinweis, wenn Prozessor, Arbeitsspeicher oder Speicherplatz 5 Tage lang über 85 % liegen. Wichtig ab 95 %.",
    ),
    (
        "security",
        "Wichtig, wenn ein Sicherheitsupdate länger als 7 Tage offen ist. Hinweis, wenn sich jemand mit Passwort anmelden darf oder ein Zertifikat in weniger als 30 Tagen abläuft.",
    ),
];

/// The standard that holds: the owner's sentence per state, the default where there is none.
pub(crate) fn standard(stored: &Value) -> Value {
    STANDARD
        .iter()
        .map(|(aspect, default)| {
            let own = stored[aspect]
                .as_str()
                .map(str::trim)
                .filter(|text| !text.is_empty());
            ((*aspect).to_owned(), json!(own.unwrap_or(default)))
        })
        .collect::<serde_json::Map<_, _>>()
        .into()
}

async fn input(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, Value, RequestTransaction), ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(db, request, 8192, Some(Scope::Area("services")), "services").await?;
    let tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    Ok((headers, value, tx))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct General {
    location: String,
    kind: String,
}

/// `POST /api/infrastructure/systems/{id}/general`: where the system stands and what kind it is.
/// The name is not changed here: the system's note and the sections of its tasks carry it.
pub(crate) async fn general(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (_, value, mut tx) = input(&db, request).await?;
    let body: General = serde_json::from_value(value).map_err(|_| invalid())?;
    let location = body.location.trim();
    if location.chars().count() > 80
        || location.chars().any(char::is_control)
        || !matches!(
            body.kind.as_str(),
            "virtualization" | "storage" | "firewall" | "switch" | "server" | "cloud"
        )
    {
        return Err(invalid());
    }
    let changed = sqlx::query(
        "UPDATE infrastructure_systems SET location=$2,kind=$3 WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(id)
    .bind(location)
    .bind(&body.kind)
    .execute(tx.connection())
    .await?
    .rows_affected();
    if changed != 1 {
        return Err(NO_SYSTEM);
    }
    tx.commit().await?;
    Ok(Json(json!({"location":location,"kind":body.kind})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Standard {
    aspect: String,
    /// One sentence in the owner's words; empty restores the default.
    text: String,
}

/// `POST /api/infrastructure/systems/{id}/standard`: the sentence one state is graded by. It holds
/// from the next check on; what is shown now stays as it was graded.
pub(crate) async fn set_standard(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (_, value, mut tx) = input(&db, request).await?;
    let body: Standard = serde_json::from_value(value).map_err(|_| invalid())?;
    let text = body.text.trim();
    if !ASPECTS.contains(&body.aspect.as_str())
        || text.chars().count() > 400
        || text.chars().any(|c| c.is_control())
    {
        return Err(invalid());
    }
    let saved: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE infrastructure_systems SET standard=CASE WHEN $3='' THEN standard-$2 ELSE standard||jsonb_build_object($2,$3) END WHERE id=$1 AND user_id=lumen_uid() RETURNING standard")
        .bind(id)
        .bind(&body.aspect)
        .bind(text)
        .fetch_optional(tx.connection())
        .await?;
    let SqlJson(saved) = saved.ok_or(NO_SYSTEM)?;
    tx.commit().await?;
    Ok(Json(json!({"standard":standard(&saved)})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Step {
    /// `test`, `address`, `key`, `host`, `confirm` (SSH) or `test`, `pin` (web interface).
    step: String,
    #[serde(default)]
    hostname: Option<String>,
    #[serde(default)]
    port: Option<u16>,
    #[serde(default)]
    user: Option<String>,
    /// The pending access to take (`confirm`).
    #[serde(default)]
    access: Option<String>,
    /// The fingerprint the person was shown and compared: of the pending access, or of the
    /// certificate to hold.
    #[serde(default)]
    fingerprint: Option<String>,
}

struct Found {
    ssh: Option<Value>,
    service: Option<Uuid>,
    pin: Option<String>,
    locked: bool,
}

async fn found(tx: &mut RequestTransaction, id: Uuid) -> Result<Found, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('ssh',ssh,'service_id',service_id,'pin',pin,'locked',locked) FROM infrastructure_systems WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let SqlJson(row) = row.ok_or(NO_SYSTEM)?;
    Ok(Found {
        ssh: Some(row["ssh"].clone()).filter(Value::is_object),
        service: row["service_id"].as_str().and_then(|id| id.parse().ok()),
        pin: row["pin"].as_str().map(str::to_owned),
        locked: row["locked"] == true,
    })
}

/// What a look at the system found, as the settings show it and keep it.
fn outcome(ok: bool, text: &str) -> Value {
    json!({"ok":ok,"text":text,"at":jiff::Timestamp::now().to_string()})
}

async fn keep(tx: &mut RequestTransaction, id: Uuid, seen: &Value) -> Result<(), ApiError> {
    sqlx::query("UPDATE infrastructure_systems SET access_check=$2 WHERE id=$1")
        .bind(id)
        .bind(SqlJson(seen))
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Log in with an access and run nothing but the empty command `true`; whether that command exists
/// there does not matter, logging in does. `Ok` with the time it took, or the reason in words.
async fn login(owner: Uuid, access: &str, host: &str, port: u16) -> Result<u128, String> {
    let addresses = crate::service_config::addresses(host, port)
        .await
        .map_err(|_| "Die Adresse ist nicht erreichbar oder nicht erlaubt.".to_owned())?;
    let started = std::time::Instant::now();
    let result = guides::access(
        Method::POST,
        &format!("/{access}/run"),
        json!({"command":"true","address":addresses[0].ip(),"seconds":15,"whole":false}),
        owner,
        35,
    )
    .await
    .map_err(|error| error.1.to_owned())?;
    match result["failure"].as_str() {
        None => Ok(started.elapsed().as_millis()),
        Some("host_key") => Err("Das System zeigt einen anderen Host-Schlüssel als den festgehaltenen. Lumen führt nichts aus.".into()),
        Some("denied") => Err("Das System hat den Schlüssel abgelehnt.".into()),
        Some("slow") => Err("Das System hat nicht rechtzeitig geantwortet.".into()),
        _ => Err("Das System ist nicht erreichbar.".into()),
    }
}

fn port(ssh: &Value) -> Result<u16, ApiError> {
    ssh["port"]
        .as_u64()
        .and_then(|port| u16::try_from(port).ok())
        .ok_or_else(invalid)
}

/// A pending access in the code runtime: the address given or the system's own, with the system's
/// key (`like`) or a new one. Nothing of the system changes here.
async fn pending(
    tx: &mut RequestTransaction,
    ssh: &Value,
    address: (&str, u16, &str),
    like: bool,
) -> Result<Value, ApiError> {
    let (host, port, user) = address;
    let origin = crate::service_config::ssh_origin(host, port);
    if crate::service_config::ssh_target(&origin).is_none()
        || user.is_empty()
        || user.len() > 64
        || !user
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
    {
        return Err(invalid());
    }
    if !crate::infrastructure::ssh_permitted(tx, host, port).await? {
        return Err(crate::api::carried(
            StatusCode::FORBIDDEN,
            &format!(
                "Dieses SSH-Ziel ist nicht freigegeben. Die Serververwaltung gibt es unter Einstellungen → Dienstzugänge → Erlaubte Dienstziele als „{origin}“ frei."
            ),
            "Dieses SSH-Ziel ist nicht freigegeben.",
        ));
    }
    let keep: Vec<String> = sqlx::query_scalar("SELECT ssh->>'access' FROM infrastructure_systems WHERE user_id=lumen_uid() AND ssh IS NOT NULL")
        .fetch_all(tx.connection())
        .await?;
    let address = crate::service_config::addresses(host, port).await?[0].ip();
    guides::access(
        Method::POST,
        "",
        json!({"hostname":host,"port":port,"user":user,"keep":keep,"address":address,
            "like":if like { ssh["access"].clone() } else { Value::Null }}),
        tx.session.id,
        40,
    )
    .await
}

/// `POST /api/infrastructure/systems/{id}/access`: the access of one system. `test` logs in and
/// keeps what it found. Over SSH, `address` (with hostname, port, user), `key` and `host` make a
/// pending access; `confirm` takes it after a login with it passed, then removes the old one. Over
/// a web interface, `pin` shows the certificate the system shows now and, with the fingerprint
/// the person compared, holds it.
pub(crate) async fn access(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, mut tx) = input(&db, request).await?;
    let body: Step = serde_json::from_value(value).map_err(|_| invalid())?;
    let system = found(&mut tx, id).await?;
    let owner = tx.session.id;
    if let Some(service) = system.service {
        return web(&db, &headers, tx, id, &system, service, &body).await;
    }
    let ssh = system.ssh.clone().ok_or(ApiError(
        StatusCode::CONFLICT,
        "Dieses System wird über eine MCP-Verbindung erreicht; sie wird unter Einstellungen → Dienstzugänge verwaltet.",
    ))?;
    if system.locked {
        return Err(LOCKED);
    }
    let held = ssh["fingerprint"].as_str().ok_or_else(invalid)?.to_owned();
    let here = (
        ssh["hostname"].as_str().ok_or_else(invalid)?.to_owned(),
        port(&ssh)?,
        ssh["user"].as_str().ok_or_else(invalid)?.to_owned(),
    );
    match body.step.as_str() {
        "test" => {
            if !crate::infrastructure::ssh_permitted(&mut tx, &here.0, here.1).await? {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieses SSH-Ziel ist nicht mehr freigegeben.",
                ));
            }
            let name = ssh["access"].as_str().ok_or_else(invalid)?.to_owned();
            tx.commit().await?;
            let seen = match login(owner, &name, &here.0, here.1).await {
                Ok(ms) => outcome(
                    true,
                    &format!(
                        "Erreicht in {ms} ms, angemeldet als {}, Host-Schlüssel stimmt.",
                        here.2
                    ),
                ),
                Err(text) => outcome(false, &text),
            };
            let mut tx = db
                .begin(&headers, &Method::POST, Scope::Area("services"))
                .await?;
            keep(&mut tx, id, &seen).await?;
            tx.commit().await?;
            Ok(Json(json!({"access_check":seen})))
        }
        "address" | "key" | "host" => {
            let (host, port, user) = if body.step == "address" {
                (
                    body.hostname
                        .as_deref()
                        .map(|host| host.trim().to_ascii_lowercase())
                        .ok_or_else(invalid)?,
                    body.port.ok_or_else(invalid)?,
                    body.user
                        .as_deref()
                        .map(str::trim)
                        .ok_or_else(invalid)?
                        .to_owned(),
                )
            } else if body.hostname.is_some() || body.port.is_some() || body.user.is_some() {
                return Err(invalid());
            } else {
                here.clone()
            };
            let made = pending(&mut tx, &ssh, (&host, port, &user), body.step != "key").await?;
            let shown = made["fingerprint"].as_str().unwrap_or_default();
            // A new key goes to the system the owner knows: its held host key must show.
            if body.step == "key" && shown != held {
                return Err(OTHER_HOST);
            }
            tx.commit().await?;
            Ok(Json(
                json!({"pending":made["id"],"fingerprint":shown,"changed":shown != held,
                "public_key":made["public_key"],"hostname":host,"port":port,"user":user}),
            ))
        }
        "confirm" => {
            let pending = body
                .access
                .as_deref()
                .filter(|name| crate::infrastructure::access_name(name))
                .ok_or_else(invalid)?;
            let compared = body.fingerprint.as_deref().ok_or_else(invalid)?;
            let used: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_systems WHERE user_id=lumen_uid() AND ssh->>'access'=$1)")
                .bind(pending)
                .fetch_one(tx.connection())
                .await?;
            if used {
                return Err(invalid());
            }
            let made = guides::access(
                Method::POST,
                &format!("/{pending}/read"),
                json!({}),
                owner,
                40,
            )
            .await?;
            let shown = made["fingerprint"].as_str().unwrap_or_default();
            // What the person compared is what is taken; a key other than the held one only so.
            if shown != compared {
                return Err(NOT_SHOWN);
            }
            let host = made["hostname"].as_str().ok_or_else(invalid)?.to_owned();
            let port = port(&made)?;
            if !crate::infrastructure::ssh_permitted(&mut tx, &host, port).await? {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieses SSH-Ziel ist nicht freigegeben.",
                ));
            }
            tx.commit().await?;
            // The check that decides: a login with the new access. Before it passed nothing of
            // the system changes and the old access stays.
            let ms = match login(owner, pending, &host, port).await {
                Ok(ms) => ms,
                Err(text) => {
                    return Err(crate::api::carried(
                        StatusCode::CONFLICT,
                        &format!(
                            "{text} Nichts wurde übernommen; der bisherige Zugang gilt weiter."
                        ),
                        "Die Prüfung ist fehlgeschlagen. Nichts wurde übernommen.",
                    ));
                }
            };
            let mut tx = db
                .begin(&headers, &Method::POST, Scope::Area("services"))
                .await?;
            let now = found(&mut tx, id).await?;
            // The system's access must still be the one the step began from.
            if now.ssh.as_ref().map(|ssh| &ssh["access"]) != Some(&ssh["access"]) || now.locked {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Der Zugang wurde inzwischen geändert. Nichts wurde übernommen.",
                ));
            }
            let mut reach = json!({"access":pending,"hostname":host,"port":port,"user":made["user"],
                "fingerprint":shown,"public_key":made["public_key"]});
            // A group key stays the group's only while it is the same key.
            if made["public_key"] == ssh["public_key"] && !ssh["group"].is_null() {
                reach["group"] = ssh["group"].clone();
            }
            let user = made["user"].as_str().unwrap_or_default().to_owned();
            let seen = outcome(
                true,
                &format!("Erreicht in {ms} ms, angemeldet als {user}, Host-Schlüssel stimmt."),
            );
            sqlx::query("UPDATE infrastructure_systems SET ssh=$2,access_check=$3 WHERE id=$1")
                .bind(id)
                .bind(SqlJson(&reach))
                .bind(SqlJson(&seen))
                .execute(tx.connection())
                .await?;
            tx.commit().await?;
            // Only now the old access goes. Its key line on the system is the owner's to remove.
            let old = ssh["access"].as_str().unwrap_or_default();
            match guides::access(Method::DELETE, &format!("/{old}"), json!({}), owner, 40).await {
                Err(error) if error.0 != StatusCode::NOT_FOUND => return Err(error),
                _ => {}
            }
            Ok(Json(
                json!({"ssh":reach,"access_check":seen,"old_key":ssh["public_key"] != made["public_key"]}),
            ))
        }
        _ => Err(invalid()),
    }
}

/// The access of a system over its web interface: its stored service access and, if one is held,
/// the certificate. `test` looks at the start page without a credential, accepting only the held
/// certificate; `pin` shows the certificate the system shows now and holds it once the person
/// sends the fingerprint they compared.
async fn web(
    db: &Database,
    headers: &HeaderMap,
    mut tx: RequestTransaction,
    id: Uuid,
    system: &Found,
    service: Uuid,
    body: &Step,
) -> Result<Json<Value>, ApiError> {
    if system.locked {
        return Err(LOCKED);
    }
    if body.hostname.is_some()
        || body.port.is_some()
        || body.user.is_some()
        || body.access.is_some()
    {
        return Err(invalid());
    }
    let (_, cfg) = crate::service_access::owned(&mut tx, service)
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::CONFLICT,
                "Der Dienstzugang wurde widerrufen oder entfernt.",
            )
        })?;
    let origin = cfg["origin"].as_str().ok_or_else(invalid)?.to_owned();
    crate::service_config::approved(&mut tx, &origin).await?;
    match body.step.as_str() {
        "test" => {
            tx.commit().await?;
            let seen = match crate::infrastructure_probe::look(&origin, system.pin.as_deref()).await
            {
                Some(_) if system.pin.is_some() => outcome(
                    true,
                    "Erreicht, das Zertifikat stimmt mit dem festgehaltenen überein.",
                ),
                Some(_) => outcome(true, "Erreicht."),
                None if system.pin.is_some() => outcome(
                    false,
                    "Nicht erreicht, oder das System zeigt ein anderes Zertifikat als das festgehaltene. Lumen sendet nichts.",
                ),
                None => outcome(false, "Das System ist nicht erreichbar."),
            };
            let mut tx = db
                .begin(headers, &Method::POST, Scope::Area("services"))
                .await?;
            keep(&mut tx, id, &seen).await?;
            tx.commit().await?;
            Ok(Json(json!({"access_check":seen})))
        }
        "pin" => {
            if system.pin.is_none() {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Für dieses System ist kein Zertifikat festgehalten.",
                ));
            }
            let (url, addresses) =
                crate::service_config::target(&format!("{origin}/"), &origin, false).await?;
            let host = url
                .host_str()
                .unwrap_or_default()
                .trim_matches(['[', ']'])
                .to_owned();
            let shown = tokio::time::timeout(
                std::time::Duration::from_secs(10),
                crate::tls_pin::shown(&host, addresses[0]),
            )
            .await
            .ok()
            .flatten()
            .ok_or(ApiError(
                StatusCode::BAD_GATEWAY,
                "Das System hat kein Zertifikat gezeigt.",
            ))?;
            let Some(compared) = body.fingerprint.as_deref() else {
                return Ok(Json(
                    json!({"fingerprint":shown,"changed":system.pin.as_deref() != Some(shown.as_str())}),
                ));
            };
            if compared != shown {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Das System zeigt nicht mehr das Zertifikat, das du verglichen hast. Nichts wurde übernommen.",
                ));
            }
            let seen = outcome(true, "Zertifikat neu festgehalten. Erreicht.");
            sqlx::query("UPDATE infrastructure_systems SET pin=$2,access_check=$3 WHERE id=$1")
                .bind(id)
                .bind(&shown)
                .bind(SqlJson(&seen))
                .execute(tx.connection())
                .await?;
            tx.commit().await?;
            Ok(Json(json!({"pin":shown,"access_check":seen})))
        }
        _ => Err(invalid()),
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Notify {
    /// `important` (Wichtig zeitnah, Hinweise in der täglichen Zusammenfassung), `digest` (alles in
    /// der täglichen Zusammenfassung) or `inbox` (nur in Lumen).
    notify: String,
}

/// `POST /api/infrastructure/systems/{id}/notify`: how the owner hears of a check's findings.
pub(crate) async fn notify(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (_, value, mut tx) = input(&db, request).await?;
    let body: Notify = serde_json::from_value(value).map_err(|_| invalid())?;
    if !matches!(body.notify.as_str(), "important" | "digest" | "inbox") {
        return Err(invalid());
    }
    let changed = sqlx::query(
        "UPDATE infrastructure_systems SET notify=$2 WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(id)
    .bind(&body.notify)
    .execute(tx.connection())
    .await?
    .rows_affected();
    if changed != 1 {
        return Err(NO_SYSTEM);
    }
    tx.commit().await?;
    Ok(Json(json!({"notify":body.notify})))
}

fn counted(count: i64, word: &str) -> String {
    format!(
        "{count} {} „{word}“",
        if count == 1 { "Befund" } else { "Befunde" }
    )
}

/// A check of the app has completed (`task`, in the transaction that completed it). For each
/// system it covered, one notice in the server's fixed words with the number of open findings per
/// grade, under one key per system so that it is updated, not stacked. It reaches the owner again
/// only when there are more findings „Wichtig“ or „Hinweis“ than the last time, then the way the
/// system says; with none left it is settled. The account's quiet hours hold as for any notice.
pub(crate) async fn checked(tx: &mut RequestTransaction, task: Uuid) -> Result<(), ApiError> {
    use crate::notification_delivery::{self as delivery, Mode, Notice};
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(concat!(
        "SELECT jsonb_build_object('id',s.id,'name',s.name,'notify',s.notify,'before',(SELECT n.origin FROM notifications n WHERE n.user_id=lumen_uid() AND n.source_key='infrastructure-findings:'||s.id),",
        "'counts',(SELECT jsonb_build_object('important',count(*) FILTER (WHERE f.severity='important'),'notice',count(*) FILTER (WHERE f.severity='notice')) FROM infrastructure_findings f WHERE f.user_id=lumen_uid() AND f.system_id=s.id AND f.kind='finding' AND f.created>=",
        crate::infrastructure::baseline!(),
        " AND NOT EXISTS(SELECT 1 FROM infrastructure_tasks j JOIN tasks t ON t.id=j.task_id WHERE j.task_id=f.task_id AND j.kind='check' AND t.state<>'completed')))",
        " FROM infrastructure_tasks i JOIN infrastructure_systems s ON s.user_id=i.user_id AND (i.system_id IS NULL OR s.id=i.system_id) WHERE i.task_id=$1 AND i.kind='check' ORDER BY s.created,s.id"
    ))
    .bind(task)
    .fetch_all(tx.connection())
    .await?;
    for SqlJson(row) in rows {
        let key = format!(
            "infrastructure-findings:{}",
            row["id"].as_str().unwrap_or_default()
        );
        let count = |of: &Value, grade: &str| of[grade].as_i64().unwrap_or(0);
        let (important, notice) = (
            count(&row["counts"], "important"),
            count(&row["counts"], "notice"),
        );
        let before = (
            count(&row["before"], "important"),
            count(&row["before"], "notice"),
        );
        let origin = json!({"kind":"infrastructure","id":row["id"],"item_id":"findings","important":important,"notice":notice});
        if important + notice == 0 {
            sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false,origin=$2,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1")
                .bind(&key)
                .bind(SqlJson(&origin))
                .execute(tx.connection())
                .await?;
            continue;
        }
        let name = row["name"].as_str().unwrap_or_default();
        let words = [(important, "Wichtig"), (notice, "Hinweis")]
            .iter()
            .filter(|(count, _)| *count > 0)
            .map(|(count, word)| counted(*count, word))
            .collect::<Vec<_>>()
            .join(" und ");
        let title = format!("Infrastruktur: Befunde an „{name}“");
        let body = format!(
            "Die Prüfung von „{name}“ hat {words} ergeben. Öffne die Infrastruktur-App für die Einzelheiten."
        );
        if important > before.0 || notice > before.1 {
            let mode = match row["notify"].as_str() {
                Some("inbox") => Mode::Inbox,
                Some("digest") => Mode::Digest,
                _ if important > before.0 => Mode::Immediate,
                _ => Mode::Digest,
            };
            let prefs = delivery::settings(tx).await?;
            delivery::publish_as(
                tx,
                Notice {
                    task_id: Some(task),
                    title: &title,
                    body: &body,
                    kind: "problem",
                    key: &key,
                    origin,
                    attention: important > 0,
                    proactive: false,
                    visible: jiff::Timestamp::now(),
                },
                &prefs,
                mode,
            )
            .await?;
        } else if (important, notice) != before {
            // Fewer than before: the notice says so, without reaching the owner again.
            sqlx::query("UPDATE notifications SET title=$2,body=$3,origin=$4,attention=$5,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1")
                .bind(&key)
                .bind(&title)
                .bind(&body)
                .bind(SqlJson(&origin))
                .bind(important > 0)
                .execute(tx.connection())
                .await?;
        }
    }
    Ok(())
}
