//! A claim makes the same command a stateless read, before and once after work.
//! Only the first observation may admit a run. The second only records what was seen.
use super::*;
use jiff::tz::TimeZone;

const INCOMPLETE: &str = "Nicht alles konnte gelesen werden.";
const CUT: &str = "Die Ausgabe ist unvollständig.";

/// Completion and the request to read again commit together. No fresh model turn.
pub(crate) async fn after(tx: &mut RequestTransaction, task: Uuid) -> Result<(), sqlx::Error> {
    sqlx::query("UPDATE routines r SET check_pending=jsonb_build_object('id',gen_random_uuid(),'revision',r.revision,
        'since',clock_timestamp(),'post',t.id,'generation',t.generation)||
        CASE WHEN t.manual_run THEN jsonb_build_object('hand',t.id) ELSE '{}'::jsonb END
        FROM tasks t WHERE t.id=$1 AND t.state='completed' AND t.routine_id=r.id AND r.revision=t.routine_revision
        AND r.check_rule IS NOT NULL AND t.engine_trace ? 'check' AND r.check_pending IS NULL")
      .bind(task).execute(tx.connection()).await?;
    Ok(())
}

/// The queue holds one lock per routine. Reclaiming a job asks after the same id, never
/// issues another command. A stale job cannot publish, even after a long tool call.
pub(crate) async fn work(db: &Database, look: &Value) -> Result<(), ApiError> {
    let actor = policy::id(look, "user_id")?;
    let id = policy::id(look, "id")?;
    let key = policy::id(&look["pending"], "id")?;
    let now = Timestamp::now();
    let mut tx = db.mcp_actor(actor).await?;
    let Some(row) = locked(&mut tx, id).await? else {
        return Ok(());
    };
    let pending = &row["check_pending"];
    if pending["id"] != look["pending"]["id"] {
        return Ok(());
    }
    let post = pending["post"].is_string();
    let fresh = pending["sent"].is_null();
    let allowed = match stands(&mut tx, &row, id, key).await {
        Ok(Some(allowed)) => allowed,
        Ok(None) => {
            clear(&mut tx, id).await?;
            tx.commit().await?;
            called_off(&row, pending).await;
            return Ok(());
        }
        Err(error) => {
            tx.rollback().await?;
            return refused(db, look, error, now).await;
        }
    };
    if allowed
        && !post
        && fresh
        && pending["hand"].is_null()
        && row["origin"] == "lumen"
        && let Some(hold) = crate::wake::gate(&mut tx, &row, now).await?
    {
        clear(&mut tx, id).await?;
        crate::wake::hold(&mut tx, id, hold).await?;
        tx.commit().await?;
        return Ok(());
    }
    // A refusal may have left the transaction without her role: nothing is written in it.
    if allowed {
        if fresh {
            mark(&mut tx, id, "sent", now).await?;
        }
        tx.commit().await?;
    } else {
        tx.rollback().await?;
    }
    let started = time(&pending["sent"]).unwrap_or(now);
    let left = (started + standstill() - now)
        .try_into()
        .unwrap_or(std::time::Duration::ZERO);
    let observed = if !allowed {
        Seen::Failed(NOT_ALLOWED.into(), String::new())
    } else if !pending["after"].is_null() {
        // The observation is already durable when a budget or a busy turn delays admission.
        let last = &row["check_last"];
        if let Some(text) = last["missing"].as_str() {
            Seen::News(text.to_owned(), last["hidden"].as_u64())
        } else {
            Seen::Failed(
                last["reason"].as_str().unwrap_or(UNCLEAR).to_owned(),
                String::new(),
            )
        }
    } else if left.is_zero() {
        Seen::Failed(TOO_LONG.into(), String::new())
    } else {
        let script = fresh
            .then(|| row["check_rule"]["command"].as_str())
            .flatten();
        match tokio::time::timeout(left, inspect(db, actor, id, key, script)).await {
            Ok(Ok(value)) => value,
            Ok(Err(ApiError(StatusCode::SERVICE_UNAVAILABLE, _)))
                if !older(&pending["since"], Timestamp::now()) && fresh =>
            {
                let mut tx = db.mcp_actor(actor).await?;
                sqlx::query("UPDATE routines SET check_pending=check_pending-'sent' WHERE id=$1 AND check_pending->>'id'=$2")
                    .bind(id).bind(key.to_string()).execute(tx.connection()).await?;
                tx.commit().await?;
                return Ok(());
            }
            Ok(Err(_)) => Seen::Failed(UNREACHABLE.into(), String::new()),
            Err(_) => Seen::Failed(TOO_LONG.into(), String::new()),
        }
    };
    if matches!(observed, Seen::Failed(..)) {
        called_off(&row, pending).await;
    }
    crate::own_computer::over(key, true).await;
    let now = Timestamp::now();
    let mut tx = db.mcp_actor(actor).await?;
    let Some(mut row) = locked(&mut tx, id).await? else {
        return Ok(());
    };
    if row["check_pending"]["id"] != pending["id"] {
        return Ok(());
    }
    let observed = match stands(&mut tx, &row, id, key).await {
        Ok(Some(true)) => observed,
        Ok(None) => {
            clear(&mut tx, id).await?;
            tx.commit().await?;
            return Ok(());
        }
        // Nothing of what was read goes anywhere: she learns it as of any look that failed.
        Ok(Some(false)) => {
            tx.rollback().await?;
            tx = db.mcp_actor(actor).await?;
            let Some(again) = locked(&mut tx, id).await? else {
                return Ok(());
            };
            if again["check_pending"]["id"] != pending["id"] || again["revision"] != row["revision"]
            {
                return Ok(());
            }
            row = again;
            Seen::Failed(NOT_ALLOWED.into(), String::new())
        }
        Err(error) => {
            tx.rollback().await?;
            return refused(db, look, error, now).await;
        }
    };
    let last = outcome(&row, observed, now);
    if post {
        let changed=sqlx::query("UPDATE tasks SET engine_trace=jsonb_set(engine_trace,'{check,after}',$1),updated=now(),revision=revision+1
           WHERE id=$2 AND routine_id=$3 AND state='completed' AND generation=$4 AND engine_trace ? 'check'
             AND NOT (engine_trace->'check' ? 'after')")
            .bind(Json(&last)).bind(policy::id(pending,"post")?).bind(id)
            .bind(pending["generation"].as_i64().ok_or_else(invalid)?).execute(tx.connection()).await?;
        if changed.rows_affected() == 1 {
            record(&mut tx, id, last).await?;
        } else {
            clear(&mut tx, id).await?;
        }
    } else {
        row["before"] = last.clone();
        if let Err(error) = admit(&mut tx, &row, id, last, now, db.origin()).await {
            tx.rollback().await?;
            return refused(db, look, error, now).await;
        }
    }
    tx.commit().await?;
    Ok(())
}

/// Whether the look goes on. `None`: the routine was changed, paused or ended, and it is called off without a word.
/// `Some(false)`: a right it needs is gone. A busy or troubled database is neither. After a refusal the transaction
/// may be without her role: the caller drops it.
async fn stands(
    tx: &mut RequestTransaction,
    row: &Value,
    id: Uuid,
    key: Uuid,
) -> Result<Option<bool>, ApiError> {
    let pending = &row["check_pending"];
    if pending["revision"] != row["revision"]
        || !row["check_rule"].is_object()
        || row["enabled"] != true && pending["hand"].is_null()
        || !row["ended"].is_null() && pending["post"].is_null()
    {
        return Ok(None);
    }
    let read = pending["tools"].as_object().into_iter().flatten();
    for tool in std::iter::once(None).chain(read.map(|(name, _)| Some(name.as_str()))) {
        match tx.look_authority(id, key, tool).await {
            Ok(_) => {}
            Err(ApiError(StatusCode::FORBIDDEN, _)) => return Ok(Some(false)),
            Err(error) => return Err(error),
        }
    }
    Ok(Some(true))
}

/// A call is outstanding until its result was obtained. Preserve that fact across a
/// worker restart. No arguments or tool answers are copied into the routine.
async fn inspect(
    db: &Database,
    actor: Uuid,
    id: Uuid,
    key: Uuid,
    script: Option<&str>,
) -> Result<Seen, ApiError> {
    let job = key.simple().to_string();
    let mut body = json!({"owner":actor,"conversation":id,"task":key,"id":job,"take":true,"wait":2,"unanswered":true});
    if let Some(script) = script {
        let start = json!({"owner":actor,"conversation":id,"command":script,"task":key,"root":key,"own":id,
            "job":job,"network":false,"transient":true,"wait":0,"project":null,"sweep":true});
        crate::own_computer::ask("run", &start, 10).await?;
    }
    loop {
        let answer = crate::own_computer::ask("call", &body, 27).await?;
        let mut tx = db.mcp_actor(actor).await?;
        tx.look_authority(id, key, None).await?;
        let call = &answer["call"];
        let Some(request) = call["request"].as_str() else {
            let over = answer["running"] != true || answer["exit_code"].is_number();
            // Also a call the server never saw: refused by `lumen-tool` itself, or never made.
            if over && answer["unanswered"] == true {
                sqlx::query("UPDATE routines SET check_pending=check_pending||'{\"unanswered\":true}'::jsonb WHERE id=$1")
                    .bind(id).execute(tx.connection()).await?;
            }
            tx.commit().await?;
            if over {
                if answer["running"] == true {
                    stop(actor, id, &job).await;
                }
                return Ok(read(&answer, true));
            }
            body["request"] = Value::Null;
            body["result"] = Value::Null;
            continue;
        };
        let name = call["name"].as_str().ok_or_else(invalid)?;
        if answer["online"] == true {
            return Err(invalid());
        }
        sqlx::query("UPDATE routines SET check_pending=check_pending||jsonb_build_object('read',true,'asking',true) WHERE id=$1")
            .bind(id).execute(tx.connection()).await?;
        tx.commit().await?;
        let result = crate::tool_dispatch::routine_read(id, key, name, &call["arguments"]).await;
        let ok = result
            .as_ref()
            .is_ok_and(|r| r.get("error").is_none() && r["isError"] != true);
        let mut tx = db.mcp_actor(actor).await?;
        tx.look_authority(id, key, ok.then_some(name)).await?;
        sqlx::query("UPDATE routines SET check_pending=(check_pending-'asking')||CASE WHEN $2 THEN
          jsonb_build_object('tools',coalesce(check_pending->'tools','{}')||jsonb_build_object($3::text,true))
          ELSE jsonb_build_object('unanswered',true) END WHERE id=$1")
            .bind(id).bind(ok).bind(name).execute(tx.connection()).await?;
        tx.commit().await?;
        body["request"] = json!(request);
        body["result"] = result.unwrap_or_else(|_| json!({"error":INCOMPLETE}));
    }
}

fn outcome(row: &Value, seen: Seen, now: Timestamp) -> Value {
    let pending = &row["check_pending"];
    let last = &row["check_last"];
    // A call that failed or never ended: what it would have told is not in the output.
    let unread = pending["asking"] == true || pending["unanswered"] == true;
    let mut value =
        json!({"at":now.to_string(),"found":last["found"]==true,"tools":pending["tools"]});
    let error = match seen {
        Seen::Nothing if unread => INCOMPLETE,
        Seen::Nothing => {
            value["outcome"] = json!("nothing");
            return value;
        }
        // Only blank lines after what is not shown: nothing to work on.
        Seen::News(text, Some(_)) if text.trim().is_empty() => CUT,
        Seen::News(text, hidden) => {
            value["outcome"] = json!("news");
            value["missing"] = json!(text);
            value["found"] = json!(true);
            if unread || hidden.is_some() {
                value["partial"] = json!(if unread { INCOMPLETE } else { CUT });
            }
            if let Some(bytes) = hidden {
                value["hidden"] = json!(bytes);
            }
            // The end alone may stay while the start changes: how much came before is part of what was printed.
            if pending["post"].is_string()
                || last["open"] == value["missing"] && last["hidden"] == value["hidden"]
            {
                value["open"] = value["missing"].clone();
            }
            return value;
        }
        Seen::Failed(reason, _) => {
            value["outcome"] = json!("failed");
            value["reason"] = json!(reason);
            return value;
        }
        _ => UNCLEAR,
    };
    value["outcome"] = json!("failed");
    value["reason"] = json!(error);
    value
}

async fn admit(
    tx: &mut RequestTransaction,
    row: &Value,
    id: Uuid,
    mut last: Value,
    now: Timestamp,
    server: &str,
) -> Result<(), ApiError> {
    if let Some(reason) = last["reason"].as_str() {
        failed(tx, row, reason, "", now, server).await?;
    } else if last["outcome"] == "nothing"
        || (last["open"].is_string() && row["check_pending"]["hand"].is_null())
    {
        record(tx, id, last).await?;
        if row["once"] == true {
            crate::wake::end(tx, id).await?;
        }
    } else {
        if let Some(obj) = last.as_object_mut() {
            obj.remove("open");
        }
        let mut data = json!({"Prüfsatz":row["check_rule"]["claim"],"es fehlt":last["missing"]});
        if last["partial"].is_string() {
            data["unvollständig"] = last["partial"].clone();
        }
        let input = format!(
            "\n\nNach der Arbeit läuft dieselbe Prüfung noch einmal. Die Person sieht, was dann noch fehlt.{}",
            crate::routine_events::input("nachsehen", &data)?
        );
        begin(tx, row, &input, last, now, server).await?;
    }
    Ok(())
}

/// How a result speaks to her: whether in English, and in which time zone, as her notices name times.
pub(crate) async fn reader(tx: &mut RequestTransaction) -> Result<(bool, TimeZone), ApiError> {
    let zone = crate::notification_delivery::settings(tx)
        .await
        .ok()
        .and_then(|hers| TimeZone::get(hers.zone()).ok());
    Ok((
        crate::english::chosen(tx).await?,
        zone.unwrap_or(TimeZone::UTC),
    ))
}

/// Only in a result a person may read. The stored model answer and push body stay unchanged.
pub(crate) fn show(tx: &RequestTransaction, value: &mut Value, en: bool, zone: &TimeZone) {
    let check = value["check"].clone();
    if let Some(fields) = value.as_object_mut() {
        fields.remove("check");
    }
    if !tx.may_show_reads(&check["before"]["tools"]) || !tx.may_show_reads(&check["after"]["tools"])
    {
        if let Some(fields) = value.as_object_mut() {
            for key in ["prompt", "result"] {
                if let Some(text) = fields.get_mut(key) {
                    *text = json!("");
                }
            }
        }
        return;
    }
    let Some(claim) = check["claim"].as_str() else {
        return;
    };
    let after = &check["after"];
    let Some(at) = after["at"].as_str() else {
        return;
    };
    let before = &check["before"];
    let say = |s: &str| crate::english::say(en, s);
    let describe = |seen: &Value, first: bool| {
        if let Some(reason) = seen["reason"].as_str() {
            let what = say("konnte nicht nachsehen");
            format!("{what}: {}", say(reason))
        } else if let Some(missing) = seen["missing"].as_str() {
            let what = say(if first { "Vorher fehlte" } else { "es fehlt" });
            let line = format!("{what}: {}", missing.trim_end());
            match seen["partial"].as_str() {
                Some(why) => format!("{line} ({})", say(why)),
                None => line,
            }
        } else if seen["outcome"] == "nothing" {
            say("nichts fehlt")
        } else {
            say("nicht geprüft")
        }
    };
    let pre = if before["missing"].is_string() {
        describe(before, true)
    } else {
        format!("{}: {}", say("Vorher"), describe(before, false))
    };
    let post = describe(after, false);
    let then = say("Danach");
    let at = time(&after["at"])
        .map(|stamp| {
            stamp
                .to_zoned_datetime(zone.clone())
                .strftime(if en {
                    "%Y-%m-%d %H:%M %Z"
                } else {
                    "%d.%m.%Y %H:%M %Z"
                })
                .to_string()
        })
        .unwrap_or_else(|| at.to_owned());
    let result = value["result"].as_str().unwrap_or("");
    let gap = if result.is_empty() { "" } else { "\n\n" };
    // The sentence is what should be true, not what is.
    let goal = say("Soll gelten:");
    value["result"] = json!(format!(
        "{result}{gap}{goal} {claim}\n{pre} · {then}: {post} · {at}"
    ));
}
