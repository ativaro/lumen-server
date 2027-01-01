//! Infrastructure, the settings of one system: how Lumen reaches it, what it is (place, kind) and
//! the standard Lumen grades its three states by. Only the owner, in the browser, changes them.
//!
//! The access of an SSH system is a trust boundary. It changes only by an explicit step of the
//! person: a new address, a new key or a new host key is first made as a pending access in the
//! code runtime, then checked by logging in with it, and only after that check passed does the
//! system use it and is the old access removed. A host key other than the held one is taken only
//! with the fingerprint the person compared (`fingerprint`), never on its own. A web system's
//! certificate is held anew the same way.
//!
//! A Lesezugang (`reader`) is an access meant only for reading; Lumen reads through it without an
//! approved line. Over SSH the server itself checks, when it is set up, at every check of the
//! access and at the start of every run that reads through it, that the account is not root and
//! may run nothing through sudo (or `true` through doas) without a password; otherwise it is
//! refused, or dropped, with the reason. The account's groups are read and shown to the person,
//! who decides. What else the account can change only the account limits. Over a web interface it
//! is a service access the person declares as reading only; only GET and HEAD go out through it.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    infrastructure_guides as guides,
    infrastructure_shares::Need,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const AT_OUTPOST: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Dieses System erreicht sein Außenposten mit dessen eigenem Schlüssel. Ein anderer Zugang heißt: den Schlüssel des Außenpostens beim Benutzer eintragen oder das System neu am Außenposten eintragen.",
);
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
) -> Result<(HeaderMap, Uri, Value, RequestTransaction), ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _slot) =
        crate::notes::input(db, request, 8192, Some(Scope::Area("services")), "services").await?;
    let tx = reopen(db, &headers, &uri, &Method::POST).await?;
    Ok((headers, uri, value, tx))
}

/// A transaction of a settings request, again after a login or a look at the system: by a
/// person in the browser who manages the Bestand the request names.
async fn reopen(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("services")).await?;
    guides::person(&tx)?;
    crate::infrastructure_shares::enter(&mut tx, uri, Need::Manage).await?;
    Ok(tx)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct General {
    location: String,
    kind: String,
    /// The groups the system stands in; left out, they stay as they are.
    #[serde(default)]
    groups: Option<Vec<String>>,
}

/// The groups of a system as the owner names them: each once (whatever its case), trimmed, 1 to
/// 40 visible characters, at most eight. `None` refuses.
pub(crate) fn groups(given: &[String]) -> Option<Vec<String>> {
    let mut kept: Vec<String> = Vec::new();
    for name in given {
        let name = name.trim();
        if !(1..=40).contains(&name.chars().count())
            || name
                .chars()
                .any(|c| c.is_control() || crate::infrastructure_guides::unseen(c))
        {
            return None;
        }
        if !kept
            .iter()
            .any(|seen| seen.to_lowercase() == name.to_lowercase())
        {
            kept.push(name.to_owned());
        }
    }
    (kept.len() <= 8).then_some(kept)
}

/// `POST /api/infrastructure/systems/{id}/general`: where the system stands, what kind it is and
/// the groups it stands in. The name is not changed here: the system's note and the sections of
/// its tasks carry it.
pub async fn general(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (_, _, value, mut tx) = input(&db, request).await?;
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
    let named = match &body.groups {
        Some(given) => Some(groups(given).ok_or_else(invalid)?),
        None => None,
    };
    let kept: Option<Vec<String>> = sqlx::query_scalar(
        "UPDATE infrastructure_systems SET location=$2,kind=$3,groups=coalesce($4,groups) WHERE id=$1 AND user_id=lumen_uid() RETURNING groups",
    )
    .bind(id)
    .bind(location)
    .bind(&body.kind)
    .bind(&named)
    .fetch_optional(tx.connection())
    .await?;
    let kept = kept.ok_or(NO_SYSTEM)?;
    tx.commit().await?;
    Ok(Json(
        json!({"location":location,"kind":body.kind,"groups":kept}),
    ))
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
pub async fn set_standard(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (_, _, value, mut tx) = input(&db, request).await?;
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
    reader: Option<Value>,
    level: String,
}

async fn found(tx: &mut RequestTransaction, id: Uuid) -> Result<Found, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('ssh',ssh,'service_id',service_id,'pin',pin,'locked',locked,'reader',reader,'level',level) FROM infrastructure_systems WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let SqlJson(row) = row.ok_or(NO_SYSTEM)?;
    Ok(Found {
        ssh: Some(row["ssh"].clone()).filter(Value::is_object),
        service: row["service_id"].as_str().and_then(|id| id.parse().ok()),
        pin: row["pin"].as_str().map(str::to_owned),
        locked: row["locked"] == true,
        reader: Some(row["reader"].clone()).filter(Value::is_object),
        level: row["level"].as_str().unwrap_or_default().to_owned(),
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

/// One plain command with an access, for the server's own look at the system: the exit code and
/// the output, or the reason in words why it did not run.
async fn ran(
    owner: Uuid,
    access: &str,
    host: &str,
    port: u16,
    command: &str,
) -> Result<(Option<i64>, String), String> {
    let addresses = crate::service_config::addresses(host, port)
        .await
        .map_err(|_| "Die Adresse ist nicht erreichbar oder nicht erlaubt.".to_owned())?;
    let result = guides::access(
        Method::POST,
        &format!("/{access}/run"),
        json!({"command":command,"address":addresses[0].ip(),"seconds":15,"whole":false}),
        owner,
        35,
    )
    .await
    .map_err(|error| error.1.to_owned())?;
    match result["failure"].as_str() {
        None => Ok((
            result["exit_code"].as_i64(),
            result["output"].as_str().unwrap_or_default().to_owned(),
        )),
        Some("host_key") => Err("Das System zeigt einen anderen Host-Schlüssel als den festgehaltenen. Lumen führt nichts aus.".into()),
        Some("denied") => Err("Das System hat den Schlüssel abgelehnt.".into()),
        Some("slow") => Err("Das System hat nicht rechtzeitig geantwortet.".into()),
        _ => Err("Das System ist nicht erreichbar.".into()),
    }
}

/// Log in with an access and run nothing but the empty command `true`; whether that command exists
/// there does not matter, logging in does. `Ok` with the time it took, or the reason in words.
async fn login(owner: Uuid, access: &str, host: &str, port: u16) -> Result<u128, String> {
    let started = std::time::Instant::now();
    ran(owner, access, host, port, "true").await?;
    Ok(started.elapsed().as_millis())
}

/// What the server asks an SSH account before it counts as a Lesezugang: its user ID, its groups,
/// whether sudo lets it run anything without a password (`sudo -n -l` succeeds only then, with
/// sudo's default „listpw“), and whether doas runs `true` for it without one. Each is one plain
/// command, so any login shell reads it; a command that is not there ends with an error, which is
/// what is wanted.
const READ_ONLY: [&str; 4] = ["id -u", "id -Gn", "sudo -n -l", "doas -n true"];

/// An SSH account as the server read it: its user ID and its groups, shown to the person.
#[derive(Debug, PartialEq)]
pub(crate) struct Account {
    pub uid: u64,
    pub groups: Vec<String>,
}

/// The last line an answer printed: a shell may greet first.
fn last(answer: Option<&(Option<i64>, String)>) -> Option<&str> {
    answer
        .filter(|(code, _)| *code == Some(0))
        .and_then(|(_, output)| output.lines().map(str::trim).rfind(|line| !line.is_empty()))
}

/// The answers to `READ_ONLY` judged: the account, or why it is no Lesezugang.
fn judged(answers: &[(Option<i64>, String)]) -> Result<Account, String> {
    let uid = last(answers.first())
        .and_then(|line| line.parse::<u64>().ok())
        .ok_or("Lumen konnte die Benutzer-ID des Kontos nicht lesen („id -u“). Ohne sie gilt es nicht als Lesezugang.")?;
    if uid == 0 {
        return Err("Das Konto ist root (Benutzer-ID 0). Root ist nie ein Lesezugang.".into());
    }
    let groups: Vec<String> = last(answers.get(1))
        .map(|line| {
            line.split_whitespace()
                .filter(|name| {
                    name.len() <= 64
                        && name.bytes().all(|c| c.is_ascii_alphanumeric() || b"._-$".contains(&c))
                })
                .take(64)
                .map(str::to_owned)
                .collect()
        })
        .filter(|groups: &Vec<String>| !groups.is_empty())
        .ok_or("Lumen konnte die Unix-Gruppen des Kontos nicht lesen („id -Gn“). Ohne sie gilt es nicht als Lesezugang.")?;
    match answers.get(2).map(|answer| answer.0) {
        Some(Some(0)) => {
            return Err("sudo lässt das Konto Befehle ohne Passwort ausführen („sudo -n -l“). Damit kann es ändern; es ist kein Lesezugang.".into());
        }
        Some(Some(_)) => {}
        _ => {
            return Err("Lumen konnte nicht feststellen, ob sudo das Konto etwas ohne Passwort ausführen lässt.".into());
        }
    }
    match answers.get(3).map(|answer| answer.0) {
        Some(Some(0)) => Err(
            "Für das Konto geht doas ohne Passwort. Damit kann es ändern; es ist kein Lesezugang."
                .into(),
        ),
        Some(Some(_)) => Ok(Account { uid, groups }),
        _ => {
            Err("Lumen konnte nicht feststellen, ob doas für das Konto ohne Passwort geht.".into())
        }
    }
}

/// Whether an SSH account counts as a Lesezugang, as far as the server can tell: not root, nothing
/// through sudo without a password, not doas without one. The outer error says the system was not
/// reached (which says nothing about the account), the inner one why the account is no
/// Lesezugang; `Ok(Ok(account))` with its user ID and groups. What else the account may change
/// (its own files, the rights of its groups) the server does not see.
pub(crate) async fn read_only(
    owner: Uuid,
    access: &str,
    host: &str,
    port: u16,
) -> Result<Result<Account, String>, String> {
    let mut answers = vec![];
    for command in READ_ONLY {
        answers.push(ran(owner, access, host, port, command).await?);
    }
    Ok(judged(&answers))
}

/// `read_only` for an account at an Außenposten (`reach` as the system keeps it): the same lines,
/// sent by the outpost.
pub(crate) async fn read_only_at(
    owner: Uuid,
    reach: &Value,
) -> Result<Result<Account, String>, String> {
    let unreached = || "Das System ist über den Außenposten nicht erreichbar.".to_owned();
    let outpost: Uuid = reach["outpost"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(unreached)?;
    let text = |name: &str| {
        reach[name]
            .as_str()
            .map(str::to_owned)
            .ok_or_else(unreached)
    };
    let port = reach["port"]
        .as_u64()
        .and_then(|port| u16::try_from(port).ok())
        .ok_or_else(unreached)?;
    let mut answers = vec![];
    for command in READ_ONLY {
        let job = lumen_outpost::Job {
            id: Uuid::new_v4().to_string(),
            system: Uuid::nil().to_string(),
            host: text("hostname")?,
            port,
            user: text("user")?,
            host_key: text("host_key")?,
            line: command.into(),
            kind: "reads".into(),
            plan: None,
            seconds: 15,
            whole: false,
        };
        let answer = crate::infrastructure_outposts::send(owner, outpost, job)
            .await
            .map_err(|error| error.1.to_owned())?;
        answers.push(match answer.failure.as_deref() {
            None => (answer.exit_code, answer.output),
            Some("host_key") => return Err("Das System zeigt einen anderen Host-Schlüssel als den festgehaltenen. Lumen führt nichts aus.".into()),
            Some("denied") => return Err("Das System hat den Schlüssel des Außenpostens abgelehnt.".into()),
            Some("slow") => return Err("Das System hat nicht rechtzeitig geantwortet.".into()),
            _ => return Err(unreached()),
        });
    }
    Ok(judged(&answers))
}

/// A refusal of a Lesezugang over SSH, in the server's words.
fn not_reader(reached: Result<Result<Account, String>, String>) -> Result<Account, ApiError> {
    match reached {
        Ok(Ok(account)) => Ok(account),
        Ok(Err(text)) => Err(crate::api::carried(
            StatusCode::CONFLICT,
            &format!("{text} Nichts wurde übernommen."),
            "Das Konto ist kein Lesezugang. Nichts wurde übernommen.",
        )),
        Err(text) => Err(crate::api::carried(
            StatusCode::BAD_GATEWAY,
            &format!("{text} Nichts wurde übernommen."),
            "Das System ist nicht erreichbar. Nichts wurde übernommen.",
        )),
    }
}

/// What the settings show and the server keeps of a checked SSH Lesezugang.
pub(crate) fn ssh_reader(access: &Value, account: &Account) -> Value {
    json!({"access":access["id"].as_str().or(access["access"].as_str()),"hostname":access["hostname"],"port":access["port"],
        "user":access["user"],"fingerprint":access["fingerprint"],"public_key":access["public_key"],
        "uid":account.uid,"groups":account.groups,"at":jiff::Timestamp::now().to_string()})
}

/// `POST /api/infrastructure/accesses/{id}/check`: what the server reads of an SSH account of the
/// caller before it becomes a Lesezugang: its user ID and groups, shown to the person before
/// anything is saved; or why it is none. Nothing is kept here.
pub async fn check_access(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = reopen(&db, &headers, &uri, &Method::POST).await?;
    if !crate::infrastructure::access_name(&id) {
        return Err(invalid());
    }
    let owner = tx.session.id;
    tx.commit().await?;
    // The runtime answers only for the caller's own accesses.
    let made = guides::access(Method::POST, &format!("/{id}/read"), json!({}), owner, 40).await?;
    let host = made["hostname"].as_str().ok_or_else(invalid)?.to_owned();
    let at = port(&made)?;
    let mut tx = reopen(&db, &headers, &uri, &Method::POST).await?;
    if !crate::infrastructure::ssh_permitted(&mut tx, &host, at).await? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses SSH-Ziel ist nicht freigegeben.",
        ));
    }
    tx.commit().await?;
    let account = not_reader(read_only(owner, &id, &host, at).await)?;
    Ok(Json(
        json!({"uid":account.uid,"groups":account.groups,"user":made["user"]}),
    ))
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
    mut tx: RequestTransaction,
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
    if !crate::infrastructure::ssh_permitted(&mut tx, host, port).await? {
        return Err(crate::api::carried(
            StatusCode::FORBIDDEN,
            &format!(
                "Dieses SSH-Ziel ist nicht freigegeben. Die Serververwaltung gibt es unter Einstellungen → Dienstzugänge → Erlaubte Dienstziele als „{origin}“ frei."
            ),
            "Dieses SSH-Ziel ist nicht freigegeben.",
        ));
    }
    let keep = crate::infrastructure::kept(&mut tx).await?;
    // No transaction waits on the name or the code runtime; the caller asks its rights again.
    let owner = tx.session.id;
    tx.commit().await?;
    let address = crate::service_config::addresses(host, port).await?[0].ip();
    guides::access(
        Method::POST,
        "",
        json!({"hostname":host,"port":port,"user":user,"keep":keep,"address":address,
            "like":if like { ssh["access"].clone() } else { Value::Null }}),
        owner,
        40,
    )
    .await
}

/// `POST /api/infrastructure/systems/{id}/access`: the access of one system. `test` logs in and
/// keeps what it found. Over SSH, `address` (with hostname, port, user), `key` and `host` make a
/// pending access, and so does `reader` (with user): a key of its own for a second account at the
/// system's address, to become its Lesezugang; `confirm` takes it after a login with it passed, then removes the old one. Over
/// a web interface, `pin` shows the certificate the system shows now and, with the fingerprint
/// the person compared, holds it.
pub async fn access(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value, mut tx) = input(&db, request).await?;
    let body: Step = serde_json::from_value(value).map_err(|_| invalid())?;
    let system = found(&mut tx, id).await?;
    let owner = tx.session.id;
    if let Some(service) = system.service {
        return web(&db, (&headers, &uri), tx, id, &system, service, &body).await;
    }
    let ssh = system.ssh.clone().ok_or(ApiError(
        StatusCode::CONFLICT,
        "Dieses System wird über eine MCP-Verbindung erreicht; sie wird unter Einstellungen → Dienstzugänge verwaltet.",
    ))?;
    if ssh["outpost"].is_string() {
        return Err(AT_OUTPOST);
    }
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
            let mut seen = match login(owner, &name, &here.0, here.1).await {
                Ok(ms) => outcome(
                    true,
                    &format!(
                        "Erreicht in {ms} ms, angemeldet als {}, Host-Schlüssel stimmt.",
                        here.2
                    ),
                ),
                Err(text) => outcome(false, &text),
            };
            // A Lesezugang is checked anew with every check of the access: an account that now
            // turns out to be root or to have sudo without a password is no longer one.
            let (mut dropped, mut renewed) = (None, None);
            if let Some(reader) = &system.reader
                && let Some(access) = reader["access"].as_str()
            {
                let port = port(reader)?;
                let host = reader["hostname"].as_str().ok_or_else(invalid)?;
                let user = reader["user"].as_str().unwrap_or_default();
                match read_only(owner, access, host, port).await {
                    Ok(Ok(account)) => {
                        seen["reader"] = json!(format!(
                            "Lesezugang {user}: Benutzer-ID {}, Unix-Gruppen {}; über sudo und doas nichts ohne Passwort.",
                            account.uid,
                            account.groups.join(", ")
                        ));
                        renewed = Some(account);
                    }
                    Ok(Err(text)) => {
                        seen["ok"] = json!(false);
                        seen["reader"] = json!(format!("Lesezugang {user} entfernt: {text}"));
                        dropped = Some(access.to_owned());
                    }
                    // Not reached says nothing about the account; it stays as it is.
                    Err(text) => {
                        seen["ok"] = json!(false);
                        seen["reader"] = json!(format!("Lesezugang {user}: {text}"));
                    }
                }
            }
            let mut tx = reopen(&db, &headers, &uri, &Method::POST).await?;
            keep(&mut tx, id, &seen).await?;
            if let Some(access) = &dropped {
                drop_reader(&mut tx, id, access, &name).await?;
            }
            // What the account is now: its groups may have changed since it was set up.
            if let Some(account) = renewed {
                sqlx::query("UPDATE infrastructure_systems SET reader=reader||jsonb_build_object('uid',$2::bigint,'groups',$3::jsonb) WHERE id=$1 AND reader IS NOT NULL")
                    .bind(id)
                    .bind(i64::try_from(account.uid).unwrap_or(i64::MAX))
                    .bind(SqlJson(&account.groups))
                    .execute(tx.connection())
                    .await?;
            }
            tx.commit().await?;
            Ok(Json(json!({"access_check":seen})))
        }
        "address" | "key" | "host" | "reader" => {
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
            } else if body.hostname.is_some() || body.port.is_some() {
                return Err(invalid());
            } else if body.step == "reader" {
                // Another account at the same address, with a key of its own.
                let user = body.user.as_deref().map(str::trim).ok_or_else(invalid)?;
                (here.0.clone(), here.1, user.to_owned())
            } else if body.user.is_some() {
                return Err(invalid());
            } else {
                here.clone()
            };
            let fresh = matches!(body.step.as_str(), "key" | "reader");
            let made = pending(tx, &ssh, (&host, port, &user), !fresh).await?;
            reopen(&db, &headers, &uri, &Method::POST)
                .await?
                .commit()
                .await?;
            let shown = made["fingerprint"].as_str().unwrap_or_default();
            // A new key goes to the system the owner knows: its held host key must show.
            if fresh && shown != held {
                return Err(OTHER_HOST);
            }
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
            tx.commit().await?;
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
            let mut tx = reopen(&db, &headers, &uri, &Method::POST).await?;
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
            let mut tx = reopen(&db, &headers, &uri, &Method::POST).await?;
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
            let mut seen = outcome(
                true,
                &format!("Erreicht in {ms} ms, angemeldet als {user}, Host-Schlüssel stimmt."),
            );
            // Was the old access also the Lesezugang, the new one is it only once checked anew. A
            // second account beside it points at the old address and host key: at another address
            // or with another host key it goes, and the person sets it up there anew.
            let mut reader = now.reader.clone();
            let mut gone = None;
            if let Some(beside) = reader.as_ref().filter(|reader| {
                reader["access"].is_string()
                    && reader["access"] != ssh["access"]
                    && (reader["hostname"] != reach["hostname"]
                        || reader["port"] != reach["port"]
                        || reader["fingerprint"] != reach["fingerprint"])
            }) {
                gone = beside["access"].as_str().map(str::to_owned);
                seen["reader"] = json!(
                    "Lesezugang entfernt: Das System hat eine neue Adresse oder einen neuen Host-Schlüssel. Richte ihn dort neu ein."
                );
                reader = None;
            }
            if reader
                .as_ref()
                .is_some_and(|reader| reader["access"] == ssh["access"])
            {
                tx.commit().await?;
                reader = match read_only(owner, pending, &host, port).await {
                    Ok(Ok(account)) => Some(ssh_reader(&reach, &account)),
                    Ok(Err(text)) | Err(text) => {
                        seen["reader"] = json!(format!("Lesezugang entfernt: {text}"));
                        None
                    }
                };
                tx = reopen(&db, &headers, &uri, &Method::POST).await?;
                let again = found(&mut tx, id).await?;
                if again.ssh.as_ref().map(|ssh| &ssh["access"]) != Some(&ssh["access"])
                    || again.locked
                {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Der Zugang wurde inzwischen geändert. Nichts wurde übernommen.",
                    ));
                }
            }
            sqlx::query(
                "UPDATE infrastructure_systems SET ssh=$2,access_check=$3,reader=$4 WHERE id=$1",
            )
            .bind(id)
            .bind(SqlJson(&reach))
            .bind(SqlJson(&seen))
            .bind(reader.map(SqlJson))
            .execute(tx.connection())
            .await?;
            replaced(&mut tx, id).await?;
            tx.commit().await?;
            if let Some(gone) = gone {
                match guides::access(Method::DELETE, &format!("/{gone}"), json!({}), owner, 40)
                    .await
                {
                    Err(error) if error.0 != StatusCode::NOT_FOUND => return Err(error),
                    _ => {}
                }
            }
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

const WITHDRAWN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Dienstzugang wurde widerrufen oder entfernt.",
);

/// The access of a system over its web interface: its stored service access and, if one is held,
/// the certificate. `test` looks at the start page without a credential, accepting only the held
/// certificate; `pin` shows the certificate the system shows now and holds it once the person
/// sends the fingerprint they compared.
async fn web(
    db: &Database,
    (headers, uri): (&HeaderMap, &Uri),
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
        .map_err(|_| WITHDRAWN)?;
    let origin = cfg["origin"].as_str().ok_or_else(invalid)?.to_owned();
    crate::service_config::approved_access(&mut tx, &cfg).await?;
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
            let mut tx = reopen(db, headers, uri, &Method::POST).await?;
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
            // No transaction waits on the system; what may be written is asked again afterwards.
            tx.commit().await?;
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
            let mut tx = reopen(db, headers, uri, &Method::POST).await?;
            let now = found(&mut tx, id).await?;
            if now.locked {
                return Err(LOCKED);
            }
            let (_, cfg) = crate::service_access::owned(&mut tx, service)
                .await
                .map_err(|_| WITHDRAWN)?;
            if now.pin != system.pin
                || now.service != system.service
                || cfg["origin"] != origin.as_str()
            {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Der Zugang wurde inzwischen geändert. Nichts wurde übernommen.",
                ));
            }
            crate::service_config::approved_access(&mut tx, &cfg).await?;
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
struct Reader {
    /// The system's own access is the Lesezugang.
    #[serde(default)]
    own: bool,
    /// A pending SSH access to the system's address for an account that can only read, made with
    /// the step `address` of the access.
    #[serde(default)]
    access: Option<String>,
    /// Another service access of the caller to the same address.
    #[serde(default)]
    service_id: Option<Uuid>,
}

const NO_READER: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Dieses System hat keinen Lesezugang.",
);

/// Whether an SSH access or a service access already belongs to a system, as its access or as
/// its Lesezugang.
async fn taken(
    tx: &mut RequestTransaction,
    access: Option<&str>,
    service: Option<Uuid>,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_systems WHERE user_id=lumen_uid() AND ($1::text IS NOT NULL AND $1 IN (ssh->>'access',reader->>'access') OR $2::uuid IS NOT NULL AND ($2=service_id OR $2::text=reader->>'service_id')))")
        .bind(access)
        .bind(service)
        .fetch_one(tx.connection())
        .await?)
}

/// `POST /api/infrastructure/systems/{id}/reader`: the system gets a Lesezugang. With `own` its
/// own access is one; the system then has no access that changes, so it must stand on „nur
/// lesen“. Over SSH, `access` is a second account at the same address with the held host key;
/// over a web interface, `service_id` a second service access to the same origin. An SSH account
/// is checked first (`read_only`): if it fails, nothing changes and the reason is said.
pub async fn reader(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value, mut tx) = input(&db, request).await?;
    let body: Reader = serde_json::from_value(value).map_err(|_| invalid())?;
    if usize::from(body.own)
        + usize::from(body.access.is_some())
        + usize::from(body.service_id.is_some())
        != 1
    {
        return Err(invalid());
    }
    let system = found(&mut tx, id).await?;
    if system.locked {
        return Err(LOCKED);
    }
    if system
        .ssh
        .as_ref()
        .is_some_and(|ssh| ssh["outpost"].is_string())
    {
        return Err(AT_OUTPOST);
    }
    if system.reader.is_some() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieses System hat schon einen Lesezugang. Entferne ihn zuerst.",
        ));
    }
    if body.own && system.level == "confirm" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das System steht auf „Mit Erlaubnis ändern“: Sein Zugang soll ändern können. Stelle es zuerst auf „Nur lesen“.",
        ));
    }
    let owner = tx.session.id;
    let reader = if let Some(ssh) = &system.ssh {
        if body.service_id.is_some() {
            return Err(invalid());
        }
        let access = if body.own {
            ssh.clone()
        } else {
            let pending = body
                .access
                .as_deref()
                .filter(|name| crate::infrastructure::access_name(name))
                .ok_or_else(invalid)?;
            if taken(&mut tx, Some(pending), None).await? {
                return Err(invalid());
            }
            tx.commit().await?;
            let mut made = guides::access(
                Method::POST,
                &format!("/{pending}/read"),
                json!({}),
                owner,
                40,
            )
            .await?;
            // The same system: its address, its port and the host key held for it.
            if made["hostname"] != ssh["hostname"] || port(&made)? != port(ssh)? {
                return Err(invalid());
            }
            if made["fingerprint"] != ssh["fingerprint"] {
                return Err(OTHER_HOST);
            }
            made["access"] = json!(pending);
            tx = reopen(&db, &headers, &uri, &Method::POST).await?;
            made
        };
        let name = access["access"].as_str().ok_or_else(invalid)?.to_owned();
        let host = access["hostname"].as_str().ok_or_else(invalid)?.to_owned();
        let at = port(&access)?;
        if !crate::infrastructure::ssh_permitted(&mut tx, &host, at).await? {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieses SSH-Ziel ist nicht mehr freigegeben.",
            ));
        }
        tx.commit().await?;
        let account = not_reader(read_only(owner, &name, &host, at).await)?;
        tx = reopen(&db, &headers, &uri, &Method::POST).await?;
        let again = found(&mut tx, id).await?;
        if again.ssh.as_ref().map(|now| &now["access"]) != Some(&ssh["access"])
            || again.reader.is_some()
            || again.locked
            || again.level != system.level
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Zugang wurde inzwischen geändert. Nichts wurde übernommen.",
            ));
        }
        ssh_reader(&access, &account)
    } else if let Some(service) = system.service {
        if body.access.is_some() {
            return Err(invalid());
        }
        let chosen = body.service_id.unwrap_or(service);
        if !body.own {
            if taken(&mut tx, None, Some(chosen)).await? {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Dieser Dienstzugang gehört schon zu einem System.",
                ));
            }
            // The same system: a service access of the caller to exactly the same origin.
            let (_, own) = crate::service_access::owned(&mut tx, service).await?;
            let (_, other) = crate::service_access::owned(&mut tx, chosen).await?;
            if own["origin"] != other["origin"] {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Ein Lesezugang geht an dieselbe Adresse wie der Dienstzugang des Systems.",
                ));
            }
        }
        json!({"service_id":chosen,"at":jiff::Timestamp::now().to_string()})
    } else {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Über eine MCP-Verbindung liest Lumen ohnehin nur mit den lesenden Werkzeugen des Dienstes.",
        ));
    };
    sqlx::query("UPDATE infrastructure_systems SET reader=$2 WHERE id=$1")
        .bind(id)
        .bind(SqlJson(&reader))
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(
        json!({"reader":crate::infrastructure::shown_reader(&reader, &system.ssh, system.service)}),
    ))
}

/// Drop a system's Lesezugang. A second SSH access goes with it; the system's own access and
/// any service access stay.
pub(crate) async fn drop_reader(
    tx: &mut RequestTransaction,
    id: Uuid,
    access: &str,
    main: &str,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE infrastructure_systems SET reader=NULL WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    if access != main && crate::infrastructure::access_name(access) {
        let owner = tx.session.id;
        match guides::access(Method::DELETE, &format!("/{access}"), json!({}), owner, 40).await {
            Err(error) if error.0 != StatusCode::NOT_FOUND => return Err(error),
            _ => {}
        }
    }
    Ok(())
}

/// `DELETE /api/infrastructure/systems/{id}/reader`: the system has no Lesezugang any more and is
/// read again only with the lines of its approved tasks.
pub async fn remove_reader(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = reopen(&db, &headers, &uri, &Method::DELETE).await?;
    let system = found(&mut tx, id).await?;
    let reader = system.reader.ok_or(NO_READER)?;
    let main = system
        .ssh
        .as_ref()
        .and_then(|ssh| ssh["access"].as_str())
        .unwrap_or_default();
    drop_reader(
        &mut tx,
        id,
        reader["access"].as_str().unwrap_or_default(),
        main,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Notify {
    /// `important` (important promptly, notices in the daily summary), `digest` (everything in
    /// the daily summary) or `inbox` (only in Lumen).
    notify: String,
}

/// `POST /api/infrastructure/systems/{id}/notify`: how the owner hears of a check's findings.
pub async fn notify(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (_, _, value, mut tx) = input(&db, request).await?;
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

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wake {
    /// For a group: its name; a system is named by the path.
    #[serde(default)]
    group: Option<String>,
    wake: bool,
}

/// `POST /api/infrastructure/systems/{id}/wake`: „Weckt dich“ for a system, set by the person in
/// the browser. A Störfall there that Lumen has not settled in 15 minutes then reaches the owner
/// also in the quiet hours. Off unless set.
pub async fn wake(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (_, _, value, mut tx) = input(&db, request).await?;
    let body: Wake = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.group.is_some() {
        return Err(invalid());
    }
    let changed = sqlx::query(
        "UPDATE infrastructure_systems SET wake=$2 WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(id)
    .bind(body.wake)
    .execute(tx.connection())
    .await?
    .rows_affected();
    if changed != 1 {
        return Err(NO_SYSTEM);
    }
    tx.commit().await?;
    Ok(Json(json!({"wake":body.wake})))
}

/// `POST /api/infrastructure/groups/wake`: „Weckt dich“ for every system of a group, as it stands
/// now and later. Only a group one of the owner's systems is in.
pub async fn wake_group(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (_, _, value, mut tx) = input(&db, request).await?;
    let body: Wake = serde_json::from_value(value).map_err(|_| invalid())?;
    let group = body.group.unwrap_or_default();
    let known: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_systems WHERE user_id=lumen_uid() AND $1=ANY(groups))")
        .bind(&group)
        .fetch_one(tx.connection())
        .await?;
    if body.wake && !known {
        return Err(ApiError(StatusCode::NOT_FOUND, "Gruppe nicht gefunden."));
    }
    let query = if body.wake {
        "INSERT INTO infrastructure_wake_groups(user_id,name) VALUES(lumen_uid(),$1) ON CONFLICT DO NOTHING"
    } else {
        "DELETE FROM infrastructure_wake_groups WHERE user_id=lumen_uid() AND name=$1"
    };
    sqlx::query(query)
        .bind(&group)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"group":group,"wake":body.wake})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Secret {
    token_secret: String,
    #[serde(default)]
    token_id: Option<String>,
    /// As `service_access::save` takes them: keep what was permitted, and try the key first.
    #[serde(default)]
    keep: bool,
    #[serde(default)]
    check: bool,
}

/// `POST /api/infrastructure/systems/{id}/secret`: a new key for a system reached over a web
/// interface, by whoever manages the Bestand. It replaces the credential of the system's service
/// access; nobody reads the old one, and the new one is not shown again.
pub async fn secret(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value, mut tx) = input(&db, request).await?;
    let body: Secret = serde_json::from_value(value).map_err(|_| invalid())?;
    let system = found(&mut tx, id).await?;
    let service = system.service.ok_or(ApiError(
        StatusCode::CONFLICT,
        "Nur ein System über eine Web-Schnittstelle hat hier einen Schlüssel. Über SSH tauschst du den Schlüssel mit einem neuen Zugang.",
    ))?;
    if system.locked {
        return Err(LOCKED);
    }
    let mut checked = None;
    if body.check {
        let (_, mut cfg) = crate::service_access::owned(&mut tx, service).await?;
        if crate::infrastructure_changes::stopped(&mut tx).await? {
            return Err(crate::service_access::HELD);
        }
        crate::service_config::approved_access(&mut tx, &cfg).await?;
        cfg["token_secret"] = json!(body.token_secret);
        if let Some(token) = &body.token_id {
            cfg["token_id"] = json!(token);
        }
        crate::service_access::exchangeable(&cfg)?;
        // No transaction waits on the system.
        tx.commit().await?;
        checked = Some(crate::service_access::try_key(&cfg, system.pin.as_deref()).await?);
        tx = reopen(&db, &headers, &uri, &Method::POST).await?;
        let now = found(&mut tx, id).await?;
        if now.locked || now.service != Some(service) {
            return Err(LOCKED);
        }
    }
    crate::service_access::replace_secret(
        &mut tx,
        service,
        &body.token_secret,
        body.token_id.as_deref(),
        body.keep,
    )
    .await?;
    replaced(&mut tx, id).await?;
    tx.commit().await?;
    let mut answer = json!({"ok":true});
    if let Some(checked) = checked {
        answer["checked"] = json!(checked);
    }
    Ok(Json(answer))
}

/// Whoever owns a system learns that someone else who manages the Bestand replaced its access (a token, or the SSH
/// access), once per replacement.
/// What was permitted keeps running; the owner's own replacement tells nothing.
async fn replaced(tx: &mut RequestTransaction, system: Uuid) -> Result<(), ApiError> {
    use crate::notification_delivery::{self as delivery, Notice};
    let Some(name) = sqlx::query_scalar::<_, String>("SELECT name FROM infrastructure_systems WHERE id=$1 AND user_id=lumen_uid() AND coalesce(current_setting('lumen.infrastructure_member',true),'')<>''")
        .bind(system)
        .fetch_optional(tx.connection())
        .await?
    else {
        return Ok(());
    };
    // The session acts for the owner from `enter` on, but keeps the name of the person who asks.
    let body = format!("{} hat den Zugang von „{name}“ ersetzt.", tx.session.name);
    let prefs = delivery::settings(tx).await?;
    delivery::publish(
        tx,
        Notice {
            task_id: None,
            title: &format!("Infrastruktur: Zugang von „{name}“ ersetzt"),
            body: &body,
            kind: "result",
            key: &format!("infrastructure-key:{system}:{}", Uuid::new_v4()),
            origin: json!({"kind":"infrastructure","id":system}),
            attention: false,
            proactive: true,
            visible: jiff::Timestamp::now(),
        },
        &prefs,
    )
    .await?;
    Ok(())
}

fn counted(count: i64, word: &str) -> String {
    format!(
        "{count} {} „{word}“",
        if count == 1 { "Befund" } else { "Befunde" }
    )
}

/// The finished check of one system in its change log: the day and the three states, no output.
/// A result unchanged since the day's last check entry is not said again, so checks every few
/// minutes leave one line a day and one per change.
async fn entered(
    tx: &mut RequestTransaction,
    task: Uuid,
    system: Option<Uuid>,
) -> Result<(), ApiError> {
    let Some(system) = system else {
        return Ok(());
    };
    let states: Vec<(String, String)> = sqlx::query_as("SELECT aspect,grade FROM infrastructure_states WHERE user_id=lumen_uid() AND task_id=$1 AND system_id=$2 AND object_id IS NULL")
        .bind(task)
        .bind(system)
        .fetch_all(tx.connection())
        .await?;
    let said: Vec<String> = [
        ("stability", "Stabilität"),
        ("performance", "Performance"),
        ("security", "Sicherheit"),
    ]
    .iter()
    .filter_map(|(aspect, word)| {
        let (_, grade) = states.iter().find(|(held, _)| held == aspect)?;
        let grade = match grade.as_str() {
            "ok" => "in Ordnung",
            "notice" => "Hinweis",
            "important" => "Wichtig",
            _ => "unbekannt",
        };
        Some(format!("{word}: {grade}"))
    })
    .collect();
    if said.len() < 3 {
        return Ok(());
    }
    let now = crate::infrastructure_changes::log_time(tx).await?;
    let line = format!("- {}", said.join(" · "));
    let entry = format!("\n### {now} UTC · Geprüft\n\n{line}\n");
    crate::infrastructure_changes::enter_log(tx, system, &entry, Some((&now[..10], &line))).await?;
    Ok(())
}

/// A run has completed (`task`, in the transaction that completed it). Without a report of its own that it assessed a
/// system completely, nothing happens. With one: the findings and notices that no longer hold are removed, and for each
/// system it covered, one notice in the server's fixed words with the number of open findings per grade, under one key
/// per system so that it is updated, not stacked. It reaches the owner again only when there are more findings „Wichtig“
/// or „Hinweis“ than the last time, then the way the system says; with none left it is settled. The account's quiet
/// hours hold as for any notice.
pub(crate) async fn checked(tx: &mut RequestTransaction, task: Uuid) -> Result<(), ApiError> {
    use crate::notification_delivery::{self as delivery, Mode, Notice};
    if !sqlx::query_scalar::<_, bool>(
        "SELECT EXISTS(SELECT 1 FROM infrastructure_assessed WHERE task_id=$1 AND user_id=lumen_uid())",
    )
    .bind(task)
    .fetch_one(tx.connection())
    .await?
    {
        return Ok(());
    }
    // Every system of the stock in one run: it assessed the whole stock, so findings of no system are superseded too.
    sqlx::query("INSERT INTO infrastructure_assessed(task_id,user_id,system_id) SELECT $1,lumen_uid(),NULL WHERE NOT EXISTS(SELECT 1 FROM infrastructure_systems s WHERE s.user_id=lumen_uid() AND NOT EXISTS(SELECT 1 FROM infrastructure_assessed a WHERE a.task_id=$1 AND a.system_id=s.id)) ON CONFLICT DO NOTHING")
        .bind(task)
        .execute(tx.connection())
        .await?;
    // What a report superseded and what an abandoned run that reported left is not kept. A run whose request names
    // every system of the stock (or that assessed it) also replaces what belongs to no system, though one of them may
    // not have been judged: that system's own findings stay, and the stock does not count as assessed.
    sqlx::query(concat!(
        "DELETE FROM infrastructure_findings f WHERE f.user_id=lumen_uid() AND (f.created<",
        crate::infrastructure::baseline!(),
        " OR EXISTS(SELECT 1 FROM infrastructure_assessed a JOIN tasks t ON t.id=a.task_id WHERE a.task_id=f.task_id AND t.state IN ('failed','cancelled','interrupted'))",
        " OR f.system_id IS NULL AND f.created<(SELECT created FROM tasks WHERE id=$1) AND NOT EXISTS(SELECT 1 FROM infrastructure_systems s WHERE s.user_id=lumen_uid()",
        " AND NOT EXISTS(SELECT 1 FROM infrastructure_assessed a WHERE a.task_id=$1 AND a.system_id=s.id) AND NOT EXISTS(SELECT 1 FROM infrastructure_tasks i WHERE i.task_id=$1 AND s.id=ANY(i.systems))))"
    ))
    .bind(task)
    .execute(tx.connection())
    .await?;
    crate::infrastructure_advisories::settle(tx).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(concat!(
        "SELECT jsonb_build_object('id',s.id,'name',s.name,'notify',s.notify,'before',(SELECT n.origin FROM notifications n WHERE n.user_id=lumen_uid() AND n.source_key='infrastructure-findings:'||s.id),",
        "'counts',(SELECT jsonb_build_object('important',count(*) FILTER (WHERE f.severity='important'),'notice',count(*) FILTER (WHERE f.severity='notice')) FROM infrastructure_findings f WHERE f.user_id=lumen_uid() AND f.system_id=s.id AND f.kind='finding' AND ",
        crate::infrastructure::holding!(),
        "))",
        " FROM infrastructure_systems s WHERE s.user_id=lumen_uid() AND EXISTS(SELECT 1 FROM infrastructure_assessed a WHERE a.task_id=$1 AND (a.system_id IS NULL OR a.system_id=s.id)) ORDER BY s.created,s.id"
    ))
    .bind(task)
    .fetch_all(tx.connection())
    .await?;
    for SqlJson(row) in &rows {
        entered(tx, task, row["id"].as_str().and_then(|id| id.parse().ok())).await?;
    }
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
        let origin = json!({"kind":"infrastructure","id":row["id"],"item_ref":"findings","important":important,"notice":notice});
        if important + notice == 0 {
            sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false,origin=$2,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1")
                .bind(&key)
                .bind(SqlJson(&origin))
                .execute(tx.connection())
                .await?;
            crate::infrastructure_shares::mirror(tx, &key).await?;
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
            crate::infrastructure_shares::publish(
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
                Some(mode),
                None,
            )
            .await?;
        } else if (important, notice) != before {
            // Fewer than before: the notice says so, without reaching the owner again.
            sqlx::query("UPDATE notifications SET title=$2,body=$3||coalesce(substring(body from '\\n\\nInformiert: [^\\n]*$'),''),origin=$4,attention=$5,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1")
                .bind(&key)
                .bind(&title)
                .bind(&body)
                .bind(SqlJson(&origin))
                .bind(important > 0)
                .execute(tx.connection())
                .await?;
            crate::infrastructure_shares::mirror(tx, &key).await?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_system_stands_in_up_to_eight_named_groups_each_once() {
        let names = |list: &[&str]| {
            list.iter()
                .map(|name| (*name).to_owned())
                .collect::<Vec<_>>()
        };
        assert_eq!(
            super::groups(&names(&[" Webserver ", "webserver", "Patch Dienstag"])),
            Some(names(&["Webserver", "Patch Dienstag"]))
        );
        assert_eq!(super::groups(&[]), Some(vec![]));
        for refused in [
            names(&[""]),
            names(&[&"x".repeat(41)]),
            names(&["a\tb"]),
            names(&["a\u{00A0}b"]),
            names(&["a\u{200B}b"]),
            names(&["1", "2", "3", "4", "5", "6", "7", "8", "9"]),
        ] {
            assert_eq!(super::groups(&refused), None, "{refused:?}");
        }
    }

    use super::*;

    fn answer(code: i64, output: &str) -> (Option<i64>, String) {
        (Some(code), output.into())
    }

    #[test]
    fn root_and_anything_through_sudo_without_a_password_are_never_a_lesezugang() {
        let groups = answer(0, "lesen adm\n");
        let reader = [
            answer(0, "1001\n"),
            groups.clone(),
            answer(1, "sudo: a password is required"),
            answer(127, ""),
        ];
        assert_eq!(
            judged(&reader),
            Ok(Account {
                uid: 1001,
                groups: vec!["lesen".into(), "adm".into()]
            })
        );
        // A shell that greets first: the last line is the answer.
        assert_eq!(
            judged(&[
                answer(0, "Welcome\n1002\n"),
                groups.clone(),
                answer(127, ""),
                answer(127, "")
            ])
            .map(|a| a.uid),
            Ok(1002)
        );
        let root = judged(&[
            answer(0, "0\n"),
            groups.clone(),
            answer(1, ""),
            answer(127, ""),
        ])
        .unwrap_err();
        assert!(root.contains("root"), "{root}");
        // One command through sudo without a password is enough to refuse: `sudo -n -l` succeeds then.
        let sudo = judged(&[
            answer(0, "1001\n"),
            groups.clone(),
            answer(0, "(root) NOPASSWD: /usr/bin/systemctl"),
            answer(127, ""),
        ])
        .unwrap_err();
        assert!(sudo.contains("ohne Passwort"), "{sudo}");
        let doas = judged(&[
            answer(0, "1001\n"),
            groups.clone(),
            answer(1, ""),
            answer(0, ""),
        ])
        .unwrap_err();
        assert!(doas.contains("doas ohne Passwort"), "{doas}");
        // What cannot be read is no Lesezugang either.
        for unread in [
            vec![
                answer(127, "id: not found"),
                groups.clone(),
                answer(1, ""),
                answer(1, ""),
            ],
            vec![
                answer(0, "uid=1001(lesen)"),
                groups.clone(),
                answer(1, ""),
                answer(1, ""),
            ],
            vec![
                answer(0, "1001"),
                answer(1, ""),
                answer(1, ""),
                answer(1, ""),
            ],
            vec![
                answer(0, "1001"),
                groups.clone(),
                (None, String::new()),
                answer(1, ""),
            ],
            vec![answer(0, "1001"), groups.clone(), answer(1, "")],
        ] {
            assert!(judged(&unread).is_err(), "{unread:?}");
        }
    }
}
