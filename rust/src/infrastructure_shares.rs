//! Mehrere Admins in einem Bestand (block 2g).
//!
//! A Bestand is the systems of one person. That person, or someone who manages the Bestand, can
//! share it with further active accounts, each with one role: „lesen“ (`read`: sees what the app
//! shows, never a credential, and may switch the Not-Aus on), „mit Erlaubnis ändern“ (`change`: also says
//! yes or no to plans and actions, starts checks, closes Störfälle) or „verwalten“
//! (`manage`: also accesses, approvals, allowances, settings and sharing). It is the pattern of
//! project and vault members, kept apart from them: a project role never gives a yes at a system.
//!
//! A request of the app names a shared Bestand with `?owner=`. `enter` asks the database for the
//! caller's role there and, if it is enough for the request, lets the transaction act for the
//! owner from then on: the owner's rows, accesses, runs and notices, as an execution already runs
//! for the owner. `tx.session.name` stays the caller's, so a yes, an approval, an allowance or the
//! Not-Aus carries the name of the person who gave it. Without `?owner=` (or with the caller's own
//! id) a request works in the caller's own Bestand, as before this stage.
//!
//! Vertretung: a Störung and a waiting plan also reach everyone who may change the Bestand and gets its
//! Mitteilungen, in fixed sentences (`About`); each may ask for themselves to be woken (`wake`).
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    infrastructure_guides as guides,
    notification_delivery::{self as delivery, Delivery, Mode, Notice},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

/// What a request needs in a shared Bestand; each includes the ones before.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) enum Need {
    Read,
    Change,
    Manage,
}

const NOT_SHARED: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diesen Bestand gibt es für dich nicht (mehr).",
);
const ONLY_READ: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "In diesem Bestand darfst du nur lesen. Erlauben darf, wer „mit Erlaubnis ändern“ oder „verwalten“ darf.",
);
const NOT_MANAGER: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Das darf nur, wer diesen Bestand verwaltet.",
);
/// Entering and removing systems stays with the person the Bestand belongs to.
pub(crate) const OWNER_ONLY: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Systeme einträgt und entfernt nur die Person, der der Bestand gehört.",
);
/// More people than this in one Bestand are not needed for two or three admins and a few readers.
const MOST: i64 = 20;

/// The person behind a request, whichever Bestand it works in.
pub(crate) struct Person {
    pub(crate) id: Uuid,
    pub(crate) name: String,
    /// Whose Bestand: `None` for the caller's own.
    pub(crate) owner: Option<Uuid>,
    /// `owner`, or the role the Bestand was shared with.
    pub(crate) role: &'static str,
}

/// The Bestand a request names with `?owner=`; `None`: the caller's own.
pub(crate) fn named(uri: &Uri) -> Result<Option<Uuid>, ApiError> {
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(uri).map_err(|_| invalid())?;
    params
        .get("owner")
        .map(|id| id.parse().map_err(|_| invalid()))
        .transpose()
}

/// From here on the transaction works for `user`: its RLS and everything that takes the account
/// from the session.
pub(crate) async fn act_as(tx: &mut RequestTransaction, user: Uuid) -> Result<(), ApiError> {
    sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
        .bind(user.to_string())
        .execute(tx.connection())
        .await?;
    tx.session.id = user;
    Ok(())
}

/// The Bestand the request works in. With `?owner=` naming someone else's, the caller's role
/// there (asked of the database, both accounts active) must be at least `need`; then the
/// transaction acts for that owner, with the caller's name kept for the Verlauf.
pub(crate) async fn enter(
    tx: &mut RequestTransaction,
    uri: &Uri,
    need: Need,
) -> Result<Person, ApiError> {
    let me = Person {
        id: tx.session.id,
        name: tx.session.name.clone(),
        owner: None,
        role: "owner",
    };
    let named = named(uri)?;
    if named == Some(me.id) {
        // One's own Bestand named outright. A transaction that already entered someone's Bestand acts
        // as that person from then on and must not be taken for them here: `enter` is called once.
        let entered: bool = sqlx::query_scalar(
            "SELECT coalesce(current_setting('lumen.infrastructure_member',true),'')<>''",
        )
        .fetch_one(tx.connection())
        .await?;
        if entered {
            return Err(invalid());
        }
    }
    let Some(owner) = named.filter(|owner| *owner != me.id) else {
        return Ok(me);
    };
    let role: Option<String> = sqlx::query_scalar("SELECT lumen_infrastructure_role($1)")
        .bind(owner)
        .fetch_one(tx.connection())
        .await?;
    let (role, may) = match role.as_deref() {
        Some("read") => ("read", Need::Read),
        Some("change") => ("change", Need::Change),
        Some("manage") => ("manage", Need::Manage),
        _ => return Err(NOT_SHARED),
    };
    if may < need {
        return Err(if need == Need::Manage {
            NOT_MANAGER
        } else {
            ONLY_READ
        });
    }
    act_as(tx, owner).await?;
    sqlx::query("SELECT set_config('lumen.infrastructure_member',$1,true)")
        .bind(me.id.to_string())
        .execute(tx.connection())
        .await?;
    // Administering the server is the caller's own right, never one of the Bestand.
    tx.session.admin = false;
    Ok(Person {
        owner: Some(owner),
        role,
        ..me
    })
}

pub(crate) const NO_VISIT: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Einen geteilten Bestand liest mit bestand nur eine Frage, die jemand mit „mit Erlaubnis ändern“ oder „verwalten“ selbst stellt.",
);

/// On the receipt of a reading with `bestand`, and of every reading of turns that rest on one, the source it came
/// from: `bestand:<owner>:<role>`, the role it was read with. `proposal_sources` judges it at every later reading.
pub(crate) const BESTAND_SOURCE: &str = "bestand:";

/// The role with which the run `task`, its person's own, may read in the Bestand `owner` shares with her; `None` else.
/// Asked for the reading itself and again for every later reading of what it gave.
pub(crate) async fn may_visit(
    tx: &mut RequestTransaction,
    owner: Uuid,
    task: Uuid,
) -> Result<Option<String>, ApiError> {
    Ok(sqlx::query_scalar("SELECT lumen_infrastructure_role($1) FROM tasks WHERE id=$2 AND actor_id=lumen_uid() AND coalesce(initiator_id,actor_id)=actor_id AND lumen_infrastructure_role($1) IN ('change','manage')")
        .bind(owner)
        .bind(task)
        .fetch_optional(tx.connection())
        .await?)
}

/// `lumen_infrastructure_read` with `bestand`: the run `task`, a person's own, reads in the Bestand `owner` shares with
/// her, as a request of the app with `?owner=` does. Only until `leave`: the savepoint gives back who the transaction
/// works for, also after a statement failed. Answers with her role in it.
pub(crate) async fn visit(
    tx: &mut RequestTransaction,
    owner: Uuid,
    task: Uuid,
) -> Result<((Uuid, bool), String), ApiError> {
    let back = (tx.session.id, tx.session.admin);
    let role = may_visit(tx, owner, task).await?.ok_or(NO_VISIT)?;
    sqlx::query("SAVEPOINT shared_inventory")
        .execute(tx.connection())
        .await?;
    act_as(tx, owner).await?;
    sqlx::query("SELECT set_config('lumen.infrastructure_member',$1,true)")
        .bind(back.0.to_string())
        .execute(tx.connection())
        .await?;
    tx.session.admin = false;
    Ok((back, role))
}

pub(crate) async fn leave(
    tx: &mut RequestTransaction,
    (person, admin): (Uuid, bool),
) -> Result<(), ApiError> {
    sqlx::query("ROLLBACK TO SAVEPOINT shared_inventory")
        .execute(tx.connection())
        .await?;
    sqlx::query("RELEASE SAVEPOINT shared_inventory")
        .execute(tx.connection())
        .await?;
    tx.session.id = person;
    tx.session.admin = admin;
    Ok(())
}

/// Keep the member's read rights when a worker acts in the owner's session.
pub(crate) async fn run_reader(tx: &mut RequestTransaction, task: Uuid) -> Result<(), ApiError> {
    let member: Option<String> = sqlx::query_scalar("SELECT set_config('lumen.infrastructure_member',initiator_id::text,true) FROM tasks WHERE id=$1 AND initiator_id<>actor_id")
        .bind(task).fetch_optional(tx.connection()).await?;
    if member.is_some()
        && !sqlx::query_scalar::<_, bool>("SELECT lumen_infrastructure_run_visible($1)")
            .bind(task)
            .fetch_one(tx.connection())
            .await?
    {
        return Err(NOT_SHARED);
    }
    Ok(())
}

/// For the page: whose Bestand it shows and the caller's role there, the people in it, and on the
/// caller's own page the Bestände shared with them.
pub(crate) async fn page(tx: &mut RequestTransaction, person: &Person) -> Result<Value, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',user_id,'role',role,'notify',notify,'added_name',added_name,'added',added) FROM infrastructure_shares WHERE owner_id=lumen_uid() ORDER BY added,user_id")
        .fetch_all(tx.connection())
        .await?;
    let ids: Vec<Uuid> = rows
        .iter()
        .filter_map(|row| row.0["id"].as_str()?.parse().ok())
        .collect();
    let (owner, names) = tx.share_people(tx.session.id, &ids).await?;
    let people: Vec<Value> = rows
        .into_iter()
        .map(|SqlJson(mut row)| {
            if let Some(name) = names.iter().find(|name| name["id"] == row["id"]) {
                row["name"] = name["name"].clone();
                row["email"] = name["email"].clone();
            }
            row
        })
        .collect();
    let shared = if person.owner.is_none() {
        let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('owner_id',owner_id,'role',role,'notify',notify,'wake',EXISTS(SELECT 1 FROM infrastructure_share_wakes w WHERE w.owner_id=s.owner_id AND w.user_id=s.user_id)) FROM infrastructure_shares s WHERE user_id=lumen_uid() AND lumen_infrastructure_role(owner_id) IS NOT NULL ORDER BY added")
            .fetch_all(tx.connection())
            .await?;
        let owners: Vec<Uuid> = rows
            .iter()
            .filter_map(|row| row.0["owner_id"].as_str()?.parse().ok())
            .collect();
        let named = tx.share_active(&owners).await?;
        rows.into_iter()
            .filter_map(|SqlJson(mut row)| {
                let name = named.iter().find(|name| name["id"] == row["owner_id"])?;
                row["name"] = name["name"].clone();
                Some(row)
            })
            .collect()
    } else {
        vec![]
    };
    Ok(
        json!({"owner":owner,"me":person.id,"own":person.owner.is_none(),"role":person.role,"people":people,"shared":shared}),
    )
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Share {
    email: String,
    role: String,
    #[serde(default)]
    notify: bool,
}

/// `POST /api/infrastructure/shares`: someone with an active account joins the Bestand, or gets
/// another role, added in the browser by its owner or by someone who manages it.
pub(crate) async fn share(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Share = serde_json::from_value(value).map_err(|_| invalid())?;
    let email = body.email.trim().to_lowercase();
    if !matches!(body.role.as_str(), "read" | "change" | "manage")
        || email.is_empty()
        || email.chars().count() > 320
    {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    let person = enter(&mut tx, &uri, Need::Manage).await?;
    let found = tx.share_recipient(&email).await?.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Unter dieser Adresse gibt es kein aktives Lumen-Konto.",
    ))?;
    let user: Uuid = found["id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    if user == tx.session.id {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Bestand gehört dieser Person schon.",
        ));
    }
    let count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM infrastructure_shares WHERE owner_id=lumen_uid() AND user_id<>$1",
    )
    .bind(user)
    .fetch_one(tx.connection())
    .await?;
    if count >= MOST {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Ein Bestand lässt sich mit höchstens 20 Personen teilen.",
        ));
    }
    sqlx::query("INSERT INTO infrastructure_shares(owner_id,user_id,role,notify,added_name) VALUES(lumen_uid(),$1,$2,$3,left($4,200)) ON CONFLICT(owner_id,user_id) DO UPDATE SET role=excluded.role,notify=excluded.notify")
        .bind(user)
        .bind(&body.role)
        .bind(body.notify)
        .bind(&person.name)
        .execute(tx.connection())
        .await?;
    if !body.notify {
        // What of this Bestand still waits for their quiet time is not sent any more; it stays to be read.
        let owner = tx.session.id;
        act_as(&mut tx, user).await?;
        sqlx::query("UPDATE notifications SET push_pending=false WHERE user_id=lumen_uid() AND starts_with(source_key,$1) AND push_pending")
            .bind(copy_key(owner, ""))
            .execute(tx.connection())
            .await?;
        act_as(&mut tx, owner).await?;
    }
    if body.role != "manage" {
        withdraw(&mut tx, user).await?;
    }
    if body.role == "read" {
        sqlx::query(
            "DELETE FROM infrastructure_share_wakes WHERE owner_id=lumen_uid() AND user_id=$1",
        )
        .bind(user)
        .execute(tx.connection())
        .await?;
    }
    tx.commit().await?;
    Ok(Json(
        json!({"id":user,"name":found["name"],"role":body.role,"notify":body.notify}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct OwnWake {
    owner: Uuid,
    wake: bool,
}

/// `POST /api/infrastructure/shares/wake`: „Weckt dich“ for a Bestand someone shares with the caller, switched by the
/// person herself in the browser. It does not `enter` the Bestand: the switch is hers, nobody else's.
pub(crate) async fn wake_own(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: OwnWake = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    let role: Option<String> = sqlx::query_scalar("SELECT lumen_infrastructure_role($1)")
        .bind(body.owner)
        .fetch_one(tx.connection())
        .await?;
    match role.as_deref() {
        Some("change" | "manage") => {}
        Some("read") => return Err(ONLY_READ),
        _ => return Err(NOT_SHARED),
    }
    let query = if body.wake {
        "INSERT INTO infrastructure_share_wakes(owner_id,user_id) VALUES($1,lumen_uid()) ON CONFLICT DO NOTHING"
    } else {
        "DELETE FROM infrastructure_share_wakes WHERE owner_id=$1 AND user_id=lumen_uid()"
    };
    sqlx::query(query)
        .bind(body.owner)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"wake":body.wake})))
}

/// A yes in advance does not outlive the role it was given with: when someone no longer manages the
/// Bestand, the Dauerfreigaben they gave (or took up again) rest until someone who manages takes
/// them up, and what they allowed „Ohne Rückfrage“ is withdrawn.
async fn withdraw(tx: &mut RequestTransaction, user: Uuid) -> Result<(), ApiError> {
    sqlx::query("UPDATE infrastructure_standing SET resting=now(),resting_detail='Wer sie erteilt hat, verwaltet den Bestand nicht mehr' WHERE user_id=lumen_uid() AND granted_by=$1 AND revoked IS NULL AND resting IS NULL")
        .bind(user)
        .execute(tx.connection())
        .await?;
    sqlx::query(
        "DELETE FROM infrastructure_allowances WHERE user_id=lumen_uid() AND granted_by=$1",
    )
    .bind(user)
    .execute(tx.connection())
    .await?;
    Ok(())
}

/// `DELETE /api/infrastructure/shares/{user}`: someone no longer shares the Bestand, removed by
/// whoever manages it, or leaving it themselves. Effective with the next request.
pub(crate) async fn unshare(
    State(db): State<Database>,
    Path(user): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    let need = if user == tx.session.id {
        Need::Read
    } else {
        Need::Manage
    };
    enter(&mut tx, &uri, need).await?;
    let gone =
        sqlx::query("DELETE FROM infrastructure_shares WHERE owner_id=lumen_uid() AND user_id=$1")
            .bind(user)
            .execute(tx.connection())
            .await?
            .rows_affected();
    if gone != 1 {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Diese Person betreut den Bestand nicht mit.",
        ));
    }
    withdraw(&mut tx, user).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

/// `GET /api/infrastructure/runs/{id}`: a run of the app as `/api/tasks/{id}` shows it, also in a
/// shared Bestand. Run visibility also applies to tool steps and retries.
pub(crate) async fn run(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("services"))
        .await?;
    enter(&mut tx, &uri, Need::Read).await?;
    let row = shown(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(row))
}

/// What the app shows of a run. The task reader of the person's own tasks is bound to their own
/// session and does not reach a run of someone else's Bestand.
pub(crate) async fn shown(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    ours(tx, id).await?;
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'kind',kind,'state',state,'result',result,'error',error,'generation',generation,'created',created,'engine_trace',jsonb_build_object('provider',engine_trace->'provider')) FROM tasks WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    Ok(row.0)
}

/// `GET /api/infrastructure/runs/{id}/tools`: the tool steps of such a run, as
/// `/api/tasks/{id}/tools` shows them.
pub(crate) async fn run_tools(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("services"))
        .await?;
    enter(&mut tx, &uri, Need::Read).await?;
    ours(&mut tx, id).await?;
    let steps = crate::assistant_activity::steps_of(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(steps))
}

/// Only runs of the app are read through it.
async fn ours(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    let ours: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM infrastructure_tasks WHERE task_id=$1 AND user_id=lumen_uid() AND lumen_infrastructure_run_visible(task_id))",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    if ours {
        Ok(())
    } else {
        Err(ApiError(
            StatusCode::NOT_FOUND,
            "Lauf nicht gefunden. Run not found.",
        ))
    }
}

/// „A, B und C“.
pub(crate) fn listed(names: &[&str]) -> String {
    match names {
        [] => String::new(),
        [one] => (*one).to_owned(),
        [rest @ .., last] => format!("{} und {last}", rest.join(", ")),
    }
}

/// „a, b und 22 weitere“: the first of `names` that fit into `room` characters, at least one, and how many more there
/// are. None when all fit. A Mitteilung holds at most 2000 characters.
fn cut(names: &[&str], room: usize) -> Option<String> {
    let mut used = 0;
    let fit = names
        .iter()
        .take_while(|name| {
            used += name.chars().count() + 2;
            used <= room + 2
        })
        .count()
        .max(1);
    (fit < names.len()).then(|| {
        let more = format!("und {} weitere", names.len() - fit);
        format!("{} {more}", names[..fit].join(", "))
    })
}

/// The systems of a plan or a Störung as a Mitteilung and the Zeitleiste name them.
pub(crate) fn systems_named(names: &[&str]) -> String {
    cut(names, 300).unwrap_or_else(|| names.join(", "))
}

/// Whether the Mitteilung under `key` is that of a Störfall; the others tell of a Messwert alone.
fn of_incident(key: &str) -> bool {
    key.starts_with("infrastructure-incident:")
}

/// What a Mitteilung is about that also goes to everyone who may change the Bestand, in fixed sentences.
pub(crate) enum About<'a> {
    /// A Störung at this system.
    Trouble(Uuid),
    /// A plan for these systems waits for a permission.
    Plan(&'a [Uuid]),
}

/// „A, B“: the systems as the person of the Bestand entered them.
async fn named_systems(tx: &mut RequestTransaction, ids: &[Uuid]) -> Result<String, ApiError> {
    let names: Vec<String> = sqlx::query_scalar("SELECT name FROM infrastructure_systems WHERE user_id=lumen_uid() AND id=ANY($1) ORDER BY array_position($1,id)")
        .bind(ids)
        .fetch_all(tx.connection())
        .await?;
    Ok(systems_named(
        &names.iter().map(String::as_str).collect::<Vec<_>>(),
    ))
}

/// The closing sentence of the fixed texts about a plan.
const BY_ROLE: &str = "Öffne die Infrastruktur-App: Was du dort sehen und erlauben darfst, richtet sich nach deiner Rolle.";

/// The closing sentence about a Störung: the Störfall itself may be closed to who may change, the system is not.
const LOOK: &str = "Öffne die Infrastruktur-App: Dort siehst du, was deine Rolle zeigt, und kannst das System selbst prüfen lassen.";

/// Title and text for who looks after the Bestand and may change it: fixed words with the names of the person and the
/// systems, nothing of the owner's notice, which can quote a system's event or a chat message.
fn fixed(owner: &str, about: &About, incident: bool, systems: &str) -> (String, String) {
    match about {
        About::Trouble(_) if incident => (
            format!("Infrastruktur: Störfall an „{systems}“"),
            format!("Im Bestand von {owner} gibt es einen Störfall an „{systems}“. {LOOK}"),
        ),
        About::Trouble(_) => (
            format!("Infrastruktur: Störung an „{systems}“"),
            format!("Im Bestand von {owner} gibt es eine Störung an „{systems}“. {LOOK}"),
        ),
        About::Plan(_) => (
            "Infrastruktur: Ein Plan wartet auf Erlaubnis".to_owned(),
            format!(
                "Im Bestand von {owner} wartet für „{systems}“ ein Plan auf Erlaubnis. {BY_ROLE}"
            ),
        ),
    }
}

/// While a copy is written for someone else, this transaction can see that one key; readers never set it.
async fn delivering(tx: &mut RequestTransaction, key: &str) -> Result<(), ApiError> {
    sqlx::query("SELECT set_config('lumen.infrastructure_delivery',$1,true)")
        .bind(key)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The key of the copies of the owner's Mitteilung under `key`.
fn copy_key(owner: Uuid, key: &str) -> String {
    format!("infrastructure-shared:{owner}:{key}")
}

/// A Mitteilung of the Bestand the transaction works in (as its owner): to the owner as before,
/// and a copy to everyone who shares the Bestand with „bekommt Mitteilungen“, each with their own
/// way and quiet hours. When it reaches anyone besides the owner, it names everyone it reached.
/// With `about` it also goes to everyone who may change the Bestand, whoever started the run, and
/// their copy holds fixed sentences instead of the owner's words.
/// Returns the names of those besides the owner.
pub(crate) async fn publish(
    tx: &mut RequestTransaction,
    notice: Notice<'_>,
    prefs: &Delivery,
    mode: Option<Mode>,
    about: Option<About<'_>>,
) -> Result<Vec<String>, ApiError> {
    let owner = tx.session.id;
    // Standing and unasked results link to the proposal, whose task owns the output.
    let proposal_notice = notice.key.starts_with("infrastructure-unasked:")
        || notice.key.starts_with("infrastructure-standing:");
    let task = match notice.task_id {
        Some(task) => Some(task),
        None if proposal_notice => {
            let proposal: Uuid =
                serde_json::from_value(notice.origin["id"].clone()).map_err(|_| invalid())?;
            sqlx::query_scalar(
                "SELECT task_id FROM infrastructure_proposals WHERE user_id=lumen_uid() AND id=$1",
            )
            .bind(proposal)
            .fetch_optional(tx.connection())
            .await?
            .flatten()
        }
        None => None,
    };
    let initiator: Option<Uuid> =
        sqlx::query_scalar("SELECT initiator_id FROM tasks WHERE actor_id=lumen_uid() AND id=$1")
            .bind(task)
            .fetch_optional(tx.connection())
            .await?
            .flatten();
    // Each with whether the copy is the fixed one.
    let rows: Vec<(Uuid, bool)> = sqlx::query_as(
        "SELECT user_id,$4 AND role<>'read' FROM infrastructure_shares WHERE owner_id=lumen_uid() AND notify AND (role='manage' OR role='change' AND user_id=$1 OR $2 AND (role<>'read' OR $3<>'decision') OR $4 AND role<>'read')",
    )
    .bind(initiator)
    .bind(task.is_none() && !proposal_notice)
    .bind(notice.kind)
    .bind(about.is_some())
    .fetch_all(tx.connection())
    .await?;
    let others = if rows.is_empty() {
        vec![]
    } else {
        let ids: Vec<Uuid> = rows.iter().map(|row| row.0).collect();
        tx.share_active(&ids).await?
    };
    let names: Vec<String> = others
        .iter()
        .filter_map(|row| row["name"].as_str().map(str::to_owned))
        .collect();
    let (own, informed) = if names.is_empty() {
        (String::new(), String::new())
    } else {
        let (own, _) = tx.share_people(owner, &[]).await?;
        let own = own["name"].as_str().unwrap_or_default().to_owned();
        let everyone: Vec<&str> = std::iter::once(own.as_str())
            .chain(names.iter().map(String::as_str))
            .collect();
        // An account name has no limit: twenty long ones are cut like the systems.
        let named = cut(&everyone, 1000).unwrap_or_else(|| listed(&everyone));
        let informed = format!("\n\nInformiert: {named}.");
        (own, informed)
    };
    let room = 2000usize.saturating_sub(informed.chars().count());
    let fit = |text: &str| format!("{}{informed}", text.chars().take(room).collect::<String>());
    let body = fit(notice.body);
    // The owner's systems are named while the transaction still works for the owner.
    let words = match &about {
        Some(about) if !others.is_empty() => {
            let systems = match about {
                About::Trouble(system) => named_systems(tx, &[*system]).await?,
                About::Plan(systems) => named_systems(tx, systems).await?,
            };
            let (title, text) = fixed(&own, about, of_incident(notice.key), &systems);
            Some((title, fit(&text)))
        }
        _ => None,
    };
    let send = async |tx: &mut RequestTransaction,
                      (title, body): (&str, &str),
                      key: &str,
                      origin: Value,
                      task: Option<Uuid>,
                      prefs: &Delivery|
           -> Result<(), ApiError> {
        let notice = Notice {
            task_id: task,
            title,
            body,
            kind: notice.kind,
            key,
            origin,
            attention: notice.attention,
            proactive: notice.proactive,
            visible: notice.visible,
        };
        match mode {
            Some(mode) => delivery::publish_as(tx, notice, prefs, mode).await?,
            None => delivery::publish(tx, notice, prefs).await?,
        };
        Ok(())
    };
    send(
        tx,
        (notice.title, &body),
        notice.key,
        notice.origin.clone(),
        notice.task_id,
        prefs,
    )
    .await?;
    if others.is_empty() {
        return Ok(names);
    }
    let key = copy_key(owner, notice.key);
    let mut origin = notice.origin.clone();
    origin["owner"] = json!(owner);
    origin["shared_initiator"] = json!(initiator);
    // A fixed copy holds nothing of a run; the mark lets who may change see it without seeing one.
    let mut deputy = origin.clone();
    deputy["deputy"] = json!(true);
    // Fixed words repeat: the time of the event renews a copy she has read, as a new value renews the owner's.
    deputy["at"] = json!(notice.visible.to_string());
    if task.is_some() || !proposal_notice {
        origin["shared_task"] = json!(task);
    }
    // An upsert may replace a previous copy whose run the recipient can no longer read.
    delivering(tx, &key).await?;
    let result = async {
        for other in &others {
            let Some(id) = other["id"].as_str().and_then(|id| id.parse::<Uuid>().ok()) else {
                continue;
            };
            act_as(tx, id).await?;
            let theirs = delivery::settings(tx).await?;
            // The run belongs to the owner; a copy opens the app at the system instead.
            let (words, origin) = match &words {
                Some((title, text)) if rows.contains(&(id, true)) => {
                    ((title.as_str(), text.as_str()), deputy.clone())
                }
                _ => ((notice.title, body.as_str()), origin.clone()),
            };
            send(tx, words, &key, origin, None, &theirs).await?;
        }
        Ok::<(), ApiError>(())
    }
    .await;
    act_as(tx, owner).await?;
    delivering(tx, "").await?;
    result?;
    Ok(names)
}

/// „Weckt dich“ for who looks after the Bestand and asked for it, for the Störfall `incident` at `system`: her copy of
/// its Mitteilung says that it is not settled, past her quiet hours. Only with „bekommt Mitteilungen“ and a role that
/// may change, not once she read her copy, and not for a Störfall that was due before she switched it on. Answers whom
/// it woke.
pub(crate) async fn wake(
    tx: &mut RequestTransaction,
    incident: Uuid,
    system: Uuid,
) -> Result<Vec<String>, ApiError> {
    let owner = tx.session.id;
    let ids: Vec<Uuid> = sqlx::query_scalar("SELECT w.user_id FROM infrastructure_share_wakes w JOIN infrastructure_shares s ON s.owner_id=w.owner_id AND s.user_id=w.user_id JOIN infrastructure_incidents i ON i.id=$1 WHERE w.owner_id=lumen_uid() AND s.notify AND s.role<>'read' AND i.opened>w.since-interval '15 minutes'")
        .bind(incident)
        .fetch_all(tx.connection())
        .await?;
    if ids.is_empty() {
        return Ok(vec![]);
    }
    let others = tx.share_active(&ids).await?;
    let (own, _) = tx.share_people(owner, &[]).await?;
    let own = own["name"].as_str().unwrap_or_default();
    let name = named_systems(tx, &[system]).await?;
    // The wake takes the place of her earlier copy, so it still says that a plan of this Störfall waits.
    let waits: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_incidents i JOIN tasks c ON c.id=ANY(i.tasks) JOIN tasks t ON t.conversation_id=c.conversation_id JOIN infrastructure_proposals p ON p.task_id=t.id WHERE i.id=$1 AND p.user_id=lumen_uid() AND p.state='pending' AND p.expires>now())")
        .bind(incident)
        .fetch_one(tx.connection())
        .await?;
    let title = format!("Infrastruktur: Weckt dich – {name}");
    let body = if waits {
        format!(
            "Im Bestand von {own} ist ein Störfall an „{name}“ seit 15 Minuten nicht behoben, und ein Plan wartet auf Erlaubnis. {LOOK}"
        )
    } else {
        format!(
            "Im Bestand von {own} ist ein Störfall an „{name}“ seit 15 Minuten nicht behoben. {LOOK}"
        )
    };
    let key = copy_key(owner, &crate::infrastructure_incidents::key(incident));
    let origin = json!({"kind":"infrastructure","id":system,"item_ref":format!("incident:{incident}"),"owner":owner,"deputy":true});
    delivering(tx, &key).await?;
    let mut woken = vec![];
    let result = async {
        for other in &others {
            let Some(id) = other["id"]
                .as_str()
                .and_then(|id| id.parse::<Uuid>().ok())
            else {
                continue;
            };
            act_as(tx, id).await?;
            let seen: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM notifications WHERE user_id=lumen_uid() AND source_key=$1 AND (read OR resolved))")
                .bind(&key)
                .fetch_one(tx.connection())
                .await?;
            if seen {
                continue;
            }
            let theirs = delivery::settings(tx).await?;
            let notice = delivery::publish_as(
                tx,
                Notice {
                    task_id: None,
                    title: &title,
                    body: &body,
                    kind: "problem",
                    key: &key,
                    origin: origin.clone(),
                    attention: true,
                    // Asked for by the person herself: the switch for unasked notices does not hold it back.
                    proactive: false,
                    visible: jiff::Timestamp::now(),
                },
                &theirs,
                Mode::Immediate,
            )
            .await?;
            delivery::past_quiet(tx, notice).await?;
            woken.push(other["name"].as_str().unwrap_or_default().to_owned());
        }
        Ok::<(), ApiError>(())
    }
    .await;
    act_as(tx, owner).await?;
    delivering(tx, "").await?;
    result?;
    Ok(woken)
}

/// The Mitteilung under `key` now says that a plan for `systems` waits: the fixed copies say it too, without
/// reaching anyone again.
pub(crate) async fn reword(
    tx: &mut RequestTransaction,
    key: &str,
    systems: &str,
) -> Result<(), ApiError> {
    let (own, _) = tx.share_people(tx.session.id, &[]).await?;
    let own = own["name"].as_str().unwrap_or_default();
    let words = if of_incident(key) {
        format!(
            "Im Bestand von {own} gibt es einen Störfall, und dazu wartet ein Plan auf Erlaubnis. Er betrifft „{systems}“. {BY_ROLE}"
        )
    } else {
        format!(
            "Im Bestand von {own} gibt es eine Störung, und dazu wartet ein Plan auf Erlaubnis. Er betrifft „{systems}“. {BY_ROLE}"
        )
    };
    sqlx::query("SELECT lumen_infrastructure_reword($1,$2)")
        .bind(key)
        .bind(words)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The owner's Mitteilung under `key` changed (settled, reworded): the copies follow.
pub(crate) async fn mirror(tx: &mut RequestTransaction, key: &str) -> Result<(), ApiError> {
    sqlx::query("SELECT lumen_infrastructure_mirror($1)")
        .bind(key)
        .execute(tx.connection())
        .await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_shared_bestand_is_named_once_by_its_owner_id() {
        let id = Uuid::new_v4();
        let uri: Uri = format!("/api/infrastructure?owner={id}").parse().unwrap();
        assert_eq!(named(&uri).ok(), Some(Some(id)));
        assert_eq!(
            named(&"/api/infrastructure".parse().unwrap()).ok(),
            Some(None)
        );
        assert!(named(&"/api/infrastructure?owner=x".parse().unwrap()).is_err());
        assert!(Need::Read < Need::Change && Need::Change < Need::Manage);
        assert_eq!(listed(&["Ada", "Ali", "Bo"]), "Ada, Ali und Bo");
        assert_eq!(listed(&["Ada"]), "Ada");
        assert_eq!(systems_named(&["mail-01", "web-02"]), "mail-01, web-02");
        assert_eq!(
            cut(&["aaaa", "bbbb", "cccc"], 10).as_deref(),
            Some("aaaa, bbbb und 1 weitere")
        );
        assert_eq!(
            cut(&["a long name", "b"], 4).as_deref(),
            Some("a long name und 1 weitere")
        );
        assert_eq!(cut(&["aaaa", "bbbb"], 10), None);
    }
}
