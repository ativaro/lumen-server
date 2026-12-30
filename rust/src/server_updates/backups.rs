//! The service calls this private probe inside the API container. Neither the
//! sheet nor its ciphertext is an argument or part of the status response.
use super::*;

pub(super) async fn command() -> Result<(), Box<dyn std::error::Error>> {
    let request: Value = serde_json::from_reader(std::io::stdin().lock()).map_err(|_| REJECTED)?;
    let zone = request["zone"].as_str().ok_or(REJECTED)?;
    let hour = request["hour"].as_i64().ok_or(REJECTED)?.try_into()?;
    let now = jiff::Timestamp::from_second(request["now"].as_i64().ok_or(REJECTED)?)?;
    let (day, next) = super::backup_clock::night(zone, hour, now)?;
    let mut response = json!({"day":day.to_string(),"next":next});
    if request["check"].is_object() {
        // A refusal is an answer too: the update service says its sentence. An older one reads only `checked`.
        match crate::storage_admin::probe_backup(&request["check"]).await {
            Ok(()) => response["checked"] = json!(true),
            Err(cause) => {
                response["checked"] = json!(false);
                response["cause"] = json!(cause);
            }
        }
    } else if let Some(cipher) = request["cipher"].as_str() {
        let value = crate::service_config::decrypt(cipher).map_err(|_| REJECTED)?;
        if value["purpose"] != "lumen-server-backup" || !value["sheet"].is_object() {
            return Err(REJECTED.into());
        }
        response["sheet"] = value["sheet"].clone();
    } else if request["sheet"].is_object() {
        let value = json!({"purpose":"lumen-server-backup","sheet":request["sheet"]});
        response["cipher"] =
            Value::String(crate::service_config::encrypt(&value).map_err(|_| REJECTED)?);
    }
    serde_json::to_writer(std::io::stdout().lock(), &response)?;
    Ok(())
}

fn problems(row: &Value, online: bool, now: i64) -> Vec<(&'static str, &'static str)> {
    let mut found = vec![];
    if row["enabled"] != true {
        return found;
    }
    if !online {
        found.push((
            "offline",
            "Der Dienst für die Serversicherung ist nicht erreichbar.",
        ));
    }
    if row["untidy"] == true {
        found.push((
            "untidy",
            "Die Serversicherung ist fertig, alte Stände sind noch nicht aufgeräumt.",
        ));
    } else if row["failed"] == true {
        found.push(("failed", "Die Serversicherung ist fehlgeschlagen."));
    }
    if row["gaps"] == true {
        found.push((
            "gaps",
            "In der letzten Serversicherung fehlt etwas oder ist beschädigt.",
        ));
    }
    if row["damaged"] == true {
        found.push((
            "damaged",
            "Ein älterer Stand der Serversicherung ist beschädigt.",
        ));
    }
    if row["probe_failed"] == true {
        found.push((
            "probe",
            "Die wöchentliche Probe der Serversicherung ist fehlgeschlagen.",
        ));
    }
    // The last backup is there while only its clean-up waits: until the next night is due nothing is overdue.
    let saved = row["untidy"] == true && row["next"].as_i64().is_some_and(|next| now < next);
    if !saved && row["warn_at"].as_i64().is_some_and(|due| now >= due) {
        found.push(("late", "Die Serversicherung ist überfällig."));
    }
    found
}

// This projection stays readable if the service or the remote store goes
// away. It contains no credentials, storage paths or individual filenames.
pub(super) async fn notify(db: &Database, mut online: bool) -> Result<(), ApiError> {
    let Some(dir) = socket().parent().map(PathBuf::from) else {
        return Ok(());
    };
    // With TCP the application and the updater do not share a disk. Keep just the public
    // notification fields beside the maintenance mark, also when the service goes offline.
    let mut current = None;
    if online && service_address().is_some() {
        let status = exchange(json!({"action":"backup","request":{"action":"status"}}))
            .await
            .ok();
        if let Some(rows) = status.as_ref().and_then(|s| s["targets"].as_array()) {
            tokio::fs::create_dir_all(&dir)
                .await
                .map_err(|_| UNREACHABLE)?;
            let mut names = std::collections::HashSet::new();
            for row in rows {
                let id = row["id"]
                    .as_str()
                    .filter(|id| id.len() == 64 && id.bytes().all(|b| b.is_ascii_hexdigit()))
                    .ok_or(UNREACHABLE)?;
                let mut note = json!({});
                for key in [
                    "name",
                    "enabled",
                    "next",
                    "failed",
                    "untidy",
                    "gaps",
                    "damaged",
                    "probe_failed",
                    "warn_at",
                ] {
                    note[key] = row[key].clone();
                }
                let file = dir.join(format!("backup-{id}.json"));
                let data = note.to_string();
                if tokio::fs::read_to_string(&file).await.ok().as_ref() != Some(&data) {
                    let temp = file.with_extension(uuid::Uuid::new_v4().to_string());
                    tokio::fs::write(&temp, data)
                        .await
                        .map_err(|_| UNREACHABLE)?;
                    tokio::fs::rename(temp, file)
                        .await
                        .map_err(|_| UNREACHABLE)?;
                }
                names.insert(id.to_owned());
            }
            current = Some(names);
        } else {
            online = false;
        }
    }
    let Ok(mut files) = tokio::fs::read_dir(dir).await else {
        return Ok(());
    };
    let mut rows = Vec::new();
    while let Ok(Some(file)) = files.next_entry().await {
        let name = file.file_name();
        let Some(id) = name
            .to_str()
            .and_then(|s| s.strip_prefix("backup-"))
            .and_then(|s| s.strip_suffix(".json"))
            // A destination on a device of one's own carries its kind, which older versions pass over.
            .map(|s| {
                s.strip_suffix(".sftp")
                    .or(s.strip_suffix(".smb"))
                    .unwrap_or(s)
            })
            .filter(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit()))
        else {
            continue;
        };
        if current.as_ref().is_some_and(|names| !names.contains(id)) {
            tokio::fs::remove_file(file.path())
                .await
                .map_err(|_| UNREACHABLE)?;
            continue;
        }
        if let Ok(data) = tokio::fs::read(file.path()).await
            && let Ok(row) = serde_json::from_slice::<Value>(&data)
        {
            rows.push((id.to_owned(), row));
        }
    }
    let mut tx = db.worker_transaction().await?;
    let admins: Vec<uuid::Uuid> = sqlx::query_scalar("SELECT id FROM users WHERE admin AND active")
        .fetch_all(&mut *tx)
        .await?;
    tx.commit().await?;
    let now = jiff::Timestamp::now();
    for user in admins {
        let mut tx = db.worker_actor(user).await?;
        let mut keys = vec![];
        for (id, row) in &rows {
            for (cause, title) in problems(row, online, now.as_second()) {
                let key = format!("server-backup:{id}:{cause}");
                let body = format!(
                    "Ziel „{}“. Bitte die Serversicherung prüfen.",
                    row["name"].as_str().unwrap_or_default()
                );
                let delivery = crate::notification_delivery::settings(&mut tx).await?;
                crate::notification_delivery::publish(
                    &mut tx,
                    crate::notification_delivery::Notice {
                        task_id: None,
                        title,
                        body: &body,
                        kind: "problem",
                        key: &key,
                        origin: json!({}),
                        attention: true,
                        proactive: false,
                        visible: now,
                    },
                    &delivery,
                )
                .await?;
                keys.push(key);
            }
        }
        sqlx::query("UPDATE notifications SET resolved=true,read=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=$1 AND source_key LIKE 'server-backup:%' AND NOT (source_key=ANY($2)) AND NOT resolved")
     .bind(user).bind(&keys).execute(tx.connection()).await?;
        tx.commit().await?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    // The service keeps `failed` while old snapshots wait to be cleared; the backup itself is there.
    #[test]
    fn a_clean_up_that_waits_is_not_a_failed_backup() {
        let causes = |untidy, next| {
            let row =
                json!({"enabled":true,"failed":true,"untidy":untidy,"warn_at":10,"next":next});
            problems(&row, true, 20)
                .iter()
                .map(|found| found.0)
                .collect::<Vec<_>>()
        };
        // The last backup is there: until the next night is due, nothing is overdue.
        assert_eq!(causes(true, 30), ["untidy"]);
        // That night has come and brought nothing yet.
        assert_eq!(causes(true, 15), ["untidy", "late"]);
        assert_eq!(causes(false, 30), ["failed", "late"]);
    }
    #[test]
    fn causes_are_independent_and_clear_when_disabled() {
        let mut row =
            json!({"enabled":true,"warn_at":20,"failed":true,"gaps":true,"probe_failed":true});
        assert_eq!(problems(&row, false, 20).len(), 5);
        assert_eq!(problems(&row, true, 19).len(), 3);
        row["enabled"] = json!(false);
        assert!(problems(&row, false, 50).is_empty());
    }
}
