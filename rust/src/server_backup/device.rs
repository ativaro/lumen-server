//! Runs as the operator on the separate backup device. systemd already owns the timer,
//! locking, result, logs and the actual backup. No command or path is supplied by the web UI.
use super::{Job, Report, now, read_report};
use std::{
    collections::HashMap,
    error::Error,
    fs,
    io::{self, Write},
    path::Path,
    process::Command,
    thread,
    time::{Duration, SystemTime},
};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn properties(unit: &str, wanted: &str) -> Result<HashMap<String, String>> {
    let output = Command::new("systemctl")
        .env("LC_ALL", "C")
        .args([
            "--user",
            "show",
            "--timestamp=unix",
            "--property",
            wanted,
            "--",
            unit,
        ])
        .output()?;
    if !output.status.success() {
        return Err("Der Sicherungsdienst lässt sich nicht abfragen.".into());
    }
    Ok(std::str::from_utf8(&output.stdout)?
        .lines()
        .filter_map(|s| s.split_once('='))
        .map(|(key, value)| (key.to_owned(), value.to_owned()))
        .collect())
}

fn stamp(value: Option<&String>) -> Option<u64> {
    value?
        .strip_prefix('@')?
        .split('.')
        .next()?
        .parse()
        .ok()
        .filter(|t| *t > 0)
}

fn observe(name: &str, previous: Option<&Job>) -> Result<Job> {
    let service = properties(
        &format!("{name}.service"),
        "LoadState,Type,ActiveState,Result,ExecMainExitTimestamp,RemainAfterExit",
    )?;
    if service.get("LoadState").map(String::as_str) != Some("loaded")
        || service.get("Type").map(String::as_str) != Some("oneshot")
        || service.get("RemainAfterExit").is_some_and(|v| v == "yes")
    {
        return Err(
            "Die Vollsicherung braucht einen eingerichteten einmaligen systemd-Dienst.".into(),
        );
    }
    let running = matches!(
        service.get("ActiveState").map(String::as_str),
        Some("activating" | "active" | "deactivating" | "reloading")
    );
    let finished = stamp(service.get("ExecMainExitTimestamp"));
    let failed = service.get("ActiveState").is_some_and(|s| s == "failed")
        || service.get("Result").is_some_and(|s| s != "success")
        || (!running && finished.is_none() && previous.is_some_and(|p| p.failed));
    let success = !running && !failed && service.get("Result").is_some_and(|s| s == "success");
    let previous_success = previous.and_then(|p| p.last_success);
    let timer = properties(
        &format!("{name}.timer"),
        "LoadState,ActiveState,NextElapseUSecRealtime",
    )
    .ok();
    let next = timer
        .filter(|p| p.get("ActiveState").is_some_and(|s| s == "active"))
        .and_then(|p| stamp(p.get("NextElapseUSecRealtime")));
    Ok(Job {
        running,
        failed,
        finished: finished.or_else(|| previous.and_then(|p| p.finished)),
        last_success: if success {
            finished.or(previous_success)
        } else {
            previous_success
        },
        next,
    })
}

fn publish(dir: &Path, report: &Report) -> Result<()> {
    let mut file = tempfile::NamedTempFile::new_in(dir)?;
    serde_json::to_writer(&mut file, report)?;
    file.flush()?;
    // The directory is private to the operator and the API; the status contains no secrets.
    use std::os::unix::fs::PermissionsExt;
    file.as_file()
        .set_permissions(fs::Permissions::from_mode(0o644))?;
    file.persist(dir.join("status.json"))?;
    Ok(())
}

fn refresh(
    dir: &Path,
    label: &str,
    full: &str,
    database: Option<&str>,
    previous: Option<&Report>,
) -> Result<Report> {
    let full_job = observe(full, previous.map(|p| &p.full))?;
    let database = database
        .map(|name| observe(name, previous.and_then(|p| p.database.as_ref())))
        .transpose()?;
    let mut report = Report {
        generation: previous.map_or_else(uuid::Uuid::new_v4, |p| p.generation),
        device: label.to_owned(),
        observed: now(),
        full: full_job,
        database,
        start_failed: false,
    };
    report.start_failed = previous.is_some_and(|p| {
        p.start_failed && p.full.finished == report.full.finished && !report.full.running
    });
    let requests = dir.join("requests");
    let marker = requests.join("start");
    let claimed = dir.join("starting");
    // A crash after claiming a request leaves its outcome uncertain. Never send it again.
    if claimed.try_exists()? {
        report.generation = uuid::Uuid::new_v4();
        report.start_failed = true;
        publish(dir, &report)?;
        fs::remove_file(&claimed)?;
    }
    match fs::rename(&marker, &claimed) {
        Ok(()) => {
            let recent = fs::symlink_metadata(&claimed).is_ok_and(|m| {
                m.is_file()
                    && m.modified()
                        .ok()
                        .and_then(|t| SystemTime::now().duration_since(t).ok())
                        .is_some_and(|age| age <= Duration::from_secs(90))
            });
            // The claimed file now lives in the device-owned directory. Only a regular
            // file of the expected length is read. The request never selects the unit.
            let generation = if recent && fs::metadata(&claimed)?.len() == 36 {
                fs::read_to_string(&claimed)
                    .ok()
                    .and_then(|s| s.parse::<uuid::Uuid>().ok())
            } else {
                None
            };
            if generation.is_some_and(|id| id != report.generation) {
                fs::remove_file(&claimed)?;
                return Ok(report);
            }
            report.generation = uuid::Uuid::new_v4();
            report.start_failed = generation.is_none();
            publish(dir, &report)?;
            if generation.is_some() && !report.full.running {
                let accepted = Command::new("systemctl")
                    .args([
                        "--user",
                        "--no-block",
                        "start",
                        "--",
                        &format!("{full}.service"),
                    ])
                    .status()?
                    .success();
                report.start_failed = !accepted;
                if accepted {
                    report.full = observe(full, Some(&report.full))?;
                }
            }
            publish(dir, &report)?;
            fs::remove_file(&claimed)?;
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => (),
        Err(e) => return Err(e.into()),
    }
    Ok(report)
}

pub fn run(args: &[String]) -> Result<()> {
    if !(3..=4).contains(&args.len()) {
        return Err("backup-device CONTROL_DIRECTORY DEVICE_NAME FULL_UNIT [DATABASE_UNIT]".into());
    }
    let dir = Path::new(&args[0]);
    let label = args[1].trim();
    if !dir.is_absolute()
        || !dir.join("requests").is_dir()
        || label.is_empty()
        || label.len() > 120
        || label.chars().any(char::is_control)
        || args[2..].iter().any(|s| {
            s.is_empty()
                || !s
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"-_.@".contains(&b))
        })
    {
        return Err("Ordner, Gerätename und Dienstnamen prüfen.".into());
    }
    let lock = fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(dir.join("device.lock"))?;
    lock.try_lock()?;
    let mut previous = match read_report(dir) {
        Ok(r) if r.device == label => Some(r),
        Ok(_) => None,
        Err(e) if e.kind() == io::ErrorKind::NotFound => None,
        Err(e) => return Err(e.into()),
    };
    loop {
        let report = refresh(
            dir,
            label,
            &args[2],
            args.get(3).map(String::as_str),
            previous.as_ref(),
        )?;
        publish(dir, &report)?;
        previous = Some(report);
        thread::sleep(Duration::from_secs(10));
    }
}
