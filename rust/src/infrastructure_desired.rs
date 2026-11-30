//! Infrastructure Soll: what is to hold for the systems of a kind or of a group, point by point.
//!
//! In a run of the app Lumen proposes a Soll (`lumen_infrastructure_desired`); only the owner
//! confirms, changes or removes it, in the browser. Every check compares each point of the
//! confirmed Soll of its system with the Ist it read and records one finding per point that names
//! the point and the reading (`lumen_infrastructure_record`). The server keeps that reading: when
//! it differs from the one of the last completed check and no plan of Lumen ran at the system in
//! between, the change did not come from Lumen. A point that no longer holds is fixed, like any
//! finding, only by a plan with the owner's yes. Nothing here knows a vendor or a setting.
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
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

const KINDS: [&str; 6] = [
    "virtualization",
    "storage",
    "firewall",
    "switch",
    "server",
    "cloud",
];
const NO_DESIRED: ApiError = ApiError(StatusCode::NOT_FOUND, "Soll nicht gefunden.");
const NO_GROUP: ApiError = ApiError(StatusCode::NOT_FOUND, "Gruppe nicht gefunden.");
/// How many readings of one point at one system stay.
const KEPT: i64 = 10;

fn line(value: &str, max: usize) -> bool {
    crate::infrastructure::plain(value.trim(), max, true) && !value.contains(['\n', '\t'])
}

/// A Soll as Lumen proposes it: for a kind of system or for a group, its name and its points.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proposal {
    #[serde(default)]
    kind: Option<String>,
    #[serde(default)]
    group: Option<String>,
    name: String,
    points: Vec<String>,
    #[serde(default)]
    reason: String,
}

fn points(name: &str, points: &[String]) -> bool {
    line(name, 60)
        && (1..=20).contains(&points.len())
        && points.iter().all(|point| line(point, 200))
        // Every point once: a reading is kept by its point.
        && points.iter().enumerate().all(|(index, point)| {
            !points[..index]
                .iter()
                .any(|other| other.trim().eq_ignore_ascii_case(point.trim()))
        })
}

fn trimmed(points: &[String]) -> Vec<&str> {
    points.iter().map(|point| point.trim()).collect()
}

/// `lumen_infrastructure_desired`: in a run of the app Lumen proposes a Soll for a kind of system
/// or for a group; a proposal for the same kind or group replaces the earlier one. It holds only
/// once the owner confirms it.
pub(crate) async fn tool(call: &mut ToolCall) -> Result<Value, ApiError> {
    let task = call.task_id().ok_or(crate::infrastructure::OUTSIDE)?;
    let body: Proposal = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let tx = &mut call.request;
    if !crate::infrastructure::run(tx, task).await? {
        return Err(crate::infrastructure::OUTSIDE);
    }
    if body.kind.is_some() == body.group.is_some()
        || body
            .kind
            .as_deref()
            .is_some_and(|kind| !KINDS.contains(&kind))
        || body.group.as_deref().is_some_and(|group| !line(group, 40))
        || !points(&body.name, &body.points)
        || !crate::infrastructure::plain(body.reason.trim(), 1000, false)
    {
        return Err(invalid());
    }
    let group = body.group.as_deref().map(str::trim);
    if let Some(group) = group {
        let known: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_systems WHERE user_id=lumen_uid() AND EXISTS(SELECT 1 FROM unnest(groups) g WHERE lower(g)=lower($1)))")
            .bind(group)
            .fetch_one(tx.connection())
            .await?;
        if !known {
            return Err(NO_GROUP);
        }
    }
    sqlx::query("INSERT INTO infrastructure_desired(id,user_id,kind,group_name,name,points,state,reason,task_id) VALUES($1,lumen_uid(),$2,$3,$4,$5,'proposed',$6,$7) ON CONFLICT(user_id,coalesce(kind,''),lower(coalesce(group_name,'')),state) DO UPDATE SET name=excluded.name,points=excluded.points,reason=excluded.reason,task_id=excluded.task_id,created=now()")
        .bind(Uuid::new_v4())
        .bind(&body.kind)
        .bind(group)
        .bind(body.name.trim())
        .bind(SqlJson(trimmed(&body.points)))
        .bind(body.reason.trim())
        .bind(task)
        .execute(tx.connection())
        .await?;
    Ok(json!({"proposed":true,
        "note":"The Soll holds only once the user confirms it in the app; until then no check compares with it."}))
}

/// The Soll of the caller, confirmed and proposed, each with the systems it applies to, and the
/// latest reading of each point at each system from a run that ended.
pub(crate) async fn listed(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let desired: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',d.id,'kind',d.kind,'group',d.group_name,'name',d.name,'points',d.points,'state',d.state,'reason',d.reason,'created',d.created,'confirmed',d.confirmed,'systems',(SELECT coalesce(jsonb_agg(s.id ORDER BY s.created,s.id),'[]'::jsonb) FROM infrastructure_systems s WHERE s.user_id=d.user_id AND (s.kind=d.kind OR EXISTS(SELECT 1 FROM unnest(s.groups) g WHERE lower(g)=lower(d.group_name))))) FROM infrastructure_desired d WHERE d.user_id=lumen_uid() ORDER BY lower(d.name),d.state,d.id LIMIT 200")
        .fetch_all(tx.connection())
        .await?;
    let results: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT DISTINCT ON (r.system_id,r.point) jsonb_build_object('system_id',r.system_id,'desired',r.desired,'point',r.point,'holds',r.holds,'reading',r.reading,'before',r.before,'before_at',r.before_at,'changed_by',r.changed_by,'at',r.created,'finding_id',r.finding_id) FROM infrastructure_desired_results r JOIN tasks t ON t.id=r.task_id WHERE r.user_id=lumen_uid() AND t.state='completed' ORDER BY r.system_id,r.point,r.created DESC LIMIT 4000")
        .fetch_all(tx.connection())
        .await?;
    Ok(json!({
        "desired": desired.into_iter().map(|row| row.0).collect::<Vec<_>>(),
        "results": results.into_iter().map(|row| row.0).collect::<Vec<_>>(),
    }))
}

/// The Soll that applies to a system, for the rules of a run: its name, whether it is confirmed and
/// its points in order, numbered from one.
pub(crate) async fn of_systems(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('system_id',s.id,'name',d.name,'state',d.state,'points',d.points) FROM infrastructure_desired d JOIN infrastructure_systems s ON s.user_id=d.user_id AND (s.kind=d.kind OR EXISTS(SELECT 1 FROM unnest(s.groups) g WHERE lower(g)=lower(d.group_name))) WHERE d.user_id=lumen_uid() ORDER BY s.id,d.state,lower(d.name)")
        .fetch_all(tx.connection())
        .await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

/// The point of a finding: which confirmed Soll of the system, which of its points, and the Ist.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Point {
    name: String,
    point: usize,
    reading: String,
}

impl Point {
    pub(crate) fn valid(&self) -> bool {
        line(&self.name, 60)
            && (1..=20).contains(&self.point)
            && crate::infrastructure::plain(self.reading.trim(), 200, true)
            && !self.reading.contains(['\n', '\t'])
    }
}

/// The text of a point of a confirmed Soll that applies to the system; the run names it by the
/// Soll's name and the point's number.
pub(crate) async fn point(
    tx: &mut RequestTransaction,
    system: Uuid,
    given: &Point,
) -> Result<String, ApiError> {
    let points: Option<SqlJson<Vec<String>>> = sqlx::query_scalar("SELECT d.points FROM infrastructure_desired d JOIN infrastructure_systems s ON s.id=$1 AND s.user_id=d.user_id AND (s.kind=d.kind OR EXISTS(SELECT 1 FROM unnest(s.groups) g WHERE lower(g)=lower(d.group_name))) WHERE d.user_id=lumen_uid() AND d.state='confirmed' AND lower(d.name)=lower($2) ORDER BY d.kind IS NULL LIMIT 1")
        .bind(system)
        .bind(given.name.trim())
        .fetch_optional(tx.connection())
        .await?;
    let SqlJson(points) = points.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Dieses System hat kein bestätigtes Soll dieses Namens. Nenne das Soll, wie es beim System steht.",
    ))?;
    points.get(given.point - 1).cloned().ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Diesen Punkt hat das Soll nicht.",
    ))
}

/// Readings are compared without regard to case, spacing and a closing full stop.
fn same(a: &str, b: &str) -> bool {
    let plain = |text: &str| {
        text.split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .trim_end_matches('.')
            .to_lowercase()
    };
    plain(a) == plain(b)
}

/// What a finding with a point of a Soll became: its reading is kept, compared with the one of the
/// last completed check of the system, whatever the grade. When it changed while no plan of Lumen
/// ran there, and the point is no deviation (it holds, or Lumen could not judge it), the server
/// records a finding of its own that says so; when it does not hold, the finding of the point is the
/// one that says so. `finding` is the run's finding.
pub(crate) async fn compared(
    tx: &mut RequestTransaction,
    task: Uuid,
    system: Uuid,
    finding: Uuid,
    (point, given): (&str, &Point),
    severity: &str,
    (area, aspect): (&str, Option<&str>),
) -> Result<(), ApiError> {
    let holds = match severity {
        "ok" => "yes",
        "unknown" => "unknown",
        _ => "no",
    };
    let reading = given.reading.trim();
    let last: Option<(String, String, String)> = sqlx::query_as("SELECT r.reading,r.holds,r.created::text FROM infrastructure_desired_results r JOIN tasks t ON t.id=r.task_id WHERE r.system_id=$1 AND r.point=$2 AND r.task_id<>$3 AND t.state='completed' ORDER BY r.created DESC LIMIT 1")
        .bind(system)
        .bind(point)
        .bind(task)
        .fetch_optional(tx.connection())
        .await?;
    // Whatever the grade, a reading is what the system showed: a different one is a change.
    let mut changed = None;
    if let Some((before, _, at)) = &last
        && !same(before, reading)
    {
        // A plan of Lumen that began to run at the system since then may have changed it.
        let lumen: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_proposals WHERE user_id=lumen_uid() AND system_id=$1 AND started IS NOT NULL AND started>=$2::text::timestamptz)")
            .bind(system)
            .bind(at)
            .fetch_one(tx.connection())
            .await?;
        changed = Some((
            before.clone(),
            at.clone(),
            if lumen { "lumen" } else { "other" },
        ));
    }
    // Someone else changed it, and the point is no deviation (it holds, or Lumen could not judge it):
    // a finding of the server's own, so that the change is seen.
    let mut linked = finding;
    if let Some((before, _, "other")) = &changed
        && holds != "no"
    {
        let stands = if holds == "yes" {
            "stimmt weiterhin"
        } else {
            "ist nach Lumens Urteil unbekannt"
        };
        linked = Uuid::new_v5(&finding, b"other");
        sqlx::query("INSERT INTO infrastructure_findings(id,user_id,system_id,task_id,kind,area,severity,title,body,sources,aspect) VALUES($1,lumen_uid(),$2,$3,'finding',$4,'notice',$5,$6,'[]',$7) ON CONFLICT(id) DO NOTHING")
            .bind(linked)
            .bind(system)
            .bind(task)
            .bind(area)
            .bind(format!("Geändert, nicht von Lumen: {point}").chars().take(200).collect::<String>())
            .bind(format!("Vorher: „{before}“. Jetzt: „{reading}“. Seit der letzten Prüfung lief an diesem System kein Plan von Lumen. Der Punkt des Solls „{}“ {stands}.", given.name.trim()))
            .bind(aspect)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("INSERT INTO infrastructure_desired_results(id,user_id,system_id,task_id,finding_id,desired,point,holds,reading,before,before_at,changed_by) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8,$9,$10::text::timestamptz,$11) ON CONFLICT(task_id,system_id,point) DO UPDATE SET finding_id=excluded.finding_id,desired=excluded.desired,holds=excluded.holds,reading=excluded.reading,before=excluded.before,before_at=excluded.before_at,changed_by=excluded.changed_by,created=now()")
        .bind(Uuid::new_v4())
        .bind(system)
        .bind(task)
        .bind(linked)
        .bind(given.name.trim())
        .bind(point)
        .bind(holds)
        .bind(reading)
        .bind(changed.as_ref().map(|(before, _, _)| before.as_str()))
        .bind(changed.as_ref().map(|(_, at, _)| at.as_str()))
        .bind(changed.as_ref().map(|(_, _, by)| *by))
        .execute(tx.connection())
        .await?;
    sqlx::query("DELETE FROM infrastructure_desired_results WHERE system_id=$1 AND point=$2 AND id NOT IN (SELECT id FROM infrastructure_desired_results WHERE system_id=$1 AND point=$2 ORDER BY created DESC LIMIT $3)")
        .bind(system)
        .bind(point)
        .bind(KEPT)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// What the owner confirms: the name and the points, as shown and perhaps changed.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Confirm {
    name: String,
    points: Vec<String>,
}

/// `POST /api/infrastructure/desired/{id}`: the owner confirms a proposed Soll or changes a
/// confirmed one (only a person in the browser). A confirmed Soll of the same kind or group is
/// replaced; from the next check on, Lumen compares with it.
pub(crate) async fn confirm(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        16 * 1024,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Confirm = serde_json::from_value(value).map_err(|_| invalid())?;
    if !points(&body.name, &body.points) {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    crate::infrastructure_shares::enter(&mut tx, &uri, Need::Change).await?;
    let scope: Option<(Option<String>, Option<String>)> = sqlx::query_as("SELECT kind,group_name FROM infrastructure_desired WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let (kind, group) = scope.ok_or(NO_DESIRED)?;
    sqlx::query("DELETE FROM infrastructure_desired WHERE user_id=lumen_uid() AND id<>$1 AND state='confirmed' AND coalesce(kind,'')=coalesce($2,'') AND lower(coalesce(group_name,''))=lower(coalesce($3,''))")
        .bind(id)
        .bind(kind)
        .bind(group)
        .execute(tx.connection())
        .await?;
    sqlx::query("UPDATE infrastructure_desired SET name=$2,points=$3,state='confirmed',confirmed=now() WHERE id=$1 AND user_id=lumen_uid()")
        .bind(id)
        .bind(body.name.trim())
        .bind(SqlJson(trimmed(&body.points)))
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"id":id})))
}

/// `DELETE /api/infrastructure/desired/{id}`: a proposal is declined, or a Soll no longer holds
/// (only a person in the browser). What earlier checks read stays with its findings.
pub(crate) async fn remove(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    Path(id): Path<Uuid>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("services"))
        .await?;
    guides::person(&tx)?;
    crate::infrastructure_shares::enter(&mut tx, &uri, Need::Change).await?;
    let removed =
        sqlx::query("DELETE FROM infrastructure_desired WHERE id=$1 AND user_id=lumen_uid()")
            .bind(id)
            .execute(tx.connection())
            .await?
            .rows_affected();
    if removed != 1 {
        return Err(NO_DESIRED);
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reading_that_differs_only_in_case_spacing_or_a_full_stop_is_the_same() {
        assert!(same(
            "PasswordAuthentication  no",
            "passwordauthentication no."
        ));
        assert!(!same("86 Regeln", "87 Regeln"));
        assert!(!same("PermitRootLogin no", "PermitRootLogin yes"));
    }

    #[test]
    fn a_soll_has_one_to_twenty_points_each_once() {
        let many = |n: usize| (0..n).map(|i| format!("Punkt {i}")).collect::<Vec<_>>();
        assert!(points("Linux-Server", &many(1)) && points("Linux-Server", &many(20)));
        assert!(!points("Linux-Server", &many(0)) && !points("Linux-Server", &many(21)));
        assert!(!points(
            "Linux-Server",
            &["Uhrzeit stimmt".into(), "uhrzeit stimmt ".into()]
        ));
        assert!(!points("Linux-Server", &["Zwei\nZeilen".into()]));
        assert!(!points("", &many(2)));
    }
}
