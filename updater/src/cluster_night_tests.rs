//! Nightly backups through the same stand-in, with real archives and a separate process for the pod.
use super::*;
use std::process::{Command, Stdio};
use std::time::Duration;

const POD: &str = "pod/synthetic-night";

pub(super) fn reply(
    dir: &Path,
    world: &mut Value,
    verb: &str,
    args: &[String],
    input: &[u8],
) -> Option<(i32, String, String)> {
    if !dir.join("night").exists() {
        return None;
    }
    let ok = |data: String| Some((0, data, String::new()));
    let fail = |message: &str| Some((1, String::new(), message.to_string()));
    let fault = world["fault"].as_str().unwrap_or_default().to_owned();
    match verb {
        "get" if args[0] == "pod/synthetic-app-0" && !world["during"].is_null() => {
            let mut pod = pod_of(world, &world["objects"][APP]);
            match world["during"].as_str().unwrap() {
                "moved" => pod["spec"]["nodeName"] = json!("node-2"),
                "gone" => return ok(String::new()),
                "deleting" => pod["metadata"]["deletionTimestamp"] = json!("now"),
                "lost" => pod["status"]["conditions"][0]["status"] = json!("Unknown"),
                _ => {}
            }
            ok(pod.to_string())
        }
        "get"
            if fault == "other" && args[0] == "pods" && args[2].ends_with("synthetic-backups") =>
        {
            let mut pod = pod_of(world, &world["objects"]["deployment/synthetic-backups"]);
            pod["spec"]["nodeName"] = json!("node-2");
            ok(json!({"items":[pod]}).to_string())
        }
        "get" if args[0] == "pod/synthetic-db-0" && world["old_pod"] == true => {
            let mut pod = pod_of(world, &world["objects"]["statefulset/synthetic-db"]);
            pod["spec"]["containers"][0]["image"] = json!(image("postgres", "fe"));
            ok(pod.to_string())
        }
        "get" if args[0] == POD => {
            let mut pod = world["night"].clone();
            if pod.is_null() {
                return ok(String::new());
            }
            if world["during"] == "once" || world["during"] == "outage" {
                if world["during"] == "once" {
                    world["during"] = Value::Null;
                }
                return fail("temporarily unavailable");
            }
            if world["during"] == "lost" {
                pod["status"]["reason"] = json!("NodeLost");
            }
            if let Ok(phase) = fs::read_to_string(dir.join("finished")) {
                pod["status"]["phase"] = json!(phase.trim());
            }
            ok(pod.to_string())
        }
        "logs" if args[0] == POD => {
            ok(fs::read_to_string(dir.join("progress")).unwrap_or_default())
        }
        "delete" if args[0] == POD => {
            if world["during"] == "lost" && !args.iter().any(|a| a == "--wait=false") {
                return fail("node unreachable");
            }
            world["night"] = Value::Null;
            ok(String::new())
        }
        "create" => {
            let mut pod: Value = serde_json::from_slice(input).unwrap();
            if pod["metadata"]["name"] != "synthetic-night" {
                return None;
            }
            world["created"] = json!(world["created"].as_u64().unwrap_or(0) + 1);
            world["manifest"] = pod.clone();
            if fault == "reject" {
                return fail("denied");
            }
            if world["quota"] == true || fault == "quota" {
                return fail("Forbidden: exceeded quota: cpu");
            }
            pod["status"] = json!({"phase":"Running"});
            if world["healthy"] == true {
                fs::write(dir.join("root/saved"), "").unwrap();
                pod["status"] = json!({"phase":"Succeeded"});
            } else if matches!(fault.as_str(), "db" | "after" | "commit" | "worker") {
                pod["status"] = json!({"phase":"Failed"});
                if fault == "worker" {
                    fs::write(dir.join("progress"),json!({"error":"Die Adresse oder ein Datenträger von Lumen wurde nicht gefunden."}).to_string()).unwrap();
                } else {
                    fs::write(dir.join("root/lock"), "").unwrap();
                    fs::write(
                        dir.join("progress"),
                        json!({"phase":fault,"bytes":1,"files":1}).to_string(),
                    )
                    .unwrap();
                }
            } else if matches!(fault.as_str(), "ImagePullBackOff" | "ErrImageNeverPull") {
                pod["status"] = json!({"phase":"Pending","containerStatuses":[{"state":{"waiting":{"reason":fault}}}]});
            } else if world["full"] == true || fault == "full" {
                pod["status"] = json!({"phase":"Pending","conditions":[{"reason":"Unschedulable","message":"Insufficient cpu"}]});
            } else if world["live"] == true {
                let _ = fs::remove_file(dir.join("finished"));
                fs::write(dir.join("start"), "").unwrap();
            } else {
                fs::write(
                    dir.join("progress"),
                    "{\"phase\":\"db\",\"bytes\":123,\"files\":1}\n",
                )
                .unwrap();
            }
            world["night"] = pod;
            ok(String::new())
        }
        "exec" if args[0] == "-i" => {
            let cmd = &args[args.iter().position(|v| v == "--").unwrap() + 1..];
            match cmd[0].as_str(){
                "printenv" if cmd[1]=="LUMEN_SECRET_KEY"=>ok(format!("{}\n",world["server_key"].as_str().unwrap())),
                "printenv" if cmd[1]=="LUMEN_ORIGIN" => {
                    let value=&world["objects"][APP]["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"];
                    ok(format!("{}\n",world["address"].as_str().or(value.as_str()).unwrap_or_default()))
                }
                "createdb"|"dropdb"|"pg_restore"|"psql" if world["healthy"]==true=>{
                    if cmd[0]=="psql" {return ok(r#"{"files":0,"users":0}"#.into());}
                    let mut sql=String::new();
                    for name in TABLES.iter().copied().chain(["storage_targets","storage_objects","files"]) {sql+=&format!("COPY public.{name} (id) FROM stdin;\n\\.\n");}
                    ok(sql+"-- PostgreSQL database dump complete\n")
                }
                "/bin/sh" if cmd[2].contains("APNS")=>ok(String::new()),
                "sh"|"/bin/sh" => {
                    let mut proc=Command::new("sh").arg("-ec").arg(cmd[2].replace("/data/server-updates",dir.join("night/app/server-updates").to_str().unwrap()))
                        .args(&cmd[3..]).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
                    proc.stdin.take().unwrap().write_all(input).unwrap();
                    let out=proc.wait_with_output().unwrap();
                    if !out.status.success(){return fail("transfer failed");}
                    ok(String::from_utf8(out.stdout).unwrap())
                }
                "df"=>ok("Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/example 90000000 0 90000000 0% /\n".into()),
                "/usr/local/bin/lumen-backend" if cmd[2]=="server-backup" => {
                    let stamp=serde_json::from_slice::<Value>(input).unwrap()["now"].as_i64().unwrap().max(Utc::now().timestamp());
                    ok(json!({"sheet":world["sheet"],"day":"today","next":stamp+86400,"checked":true,"cipher":"sealed-test"}).to_string())
                }
                "/usr/local/bin/lumen-backend" if cmd[2]=="server-objects" => {
                    world["fetched"]=json!(true);
                    ok(if cmd.len()>3 {"test".into()} else {"4\ntestok\n".into()})
                }
                _ => None
            }
        }
        _ => None,
    }
}

#[tokio::test]
async fn worker() {
    let Ok(dir) = std::env::var("NIGHT_TEST") else {
        return;
    };
    let dir = PathBuf::from(dir);
    let _ = rustls::crypto::ring::default_provider().install_default();
    let settings = dir.join("settings");
    fs::create_dir_all(&settings).unwrap();
    fs::write(
        settings.join("update-source.json"),
        r#"{"channel":"","registry":"example.test/lumen"}"#,
    )
    .unwrap();
    let der = [
        &[48, 42, 48, 5, 6, 3, 43, 101, 112, 3, 33, 0][..],
        keys().public_key().as_ref(),
    ]
    .concat();
    fs::write(
        settings.join("release.pub"),
        format!(
            "-----BEGIN PUBLIC KEY-----\n{}\n-----END PUBLIC KEY-----\n",
            BASE64_STANDARD.encode(der)
        ),
    )
    .unwrap();
    let mut rt = crate::runtime::server_backup::open_night(
        dir.join("night"),
        settings,
        "synthetic".into(),
        "space".into(),
    )
    .unwrap();
    rt.programs = format!("{}:/usr/bin:/bin", dir.join("bin").display());
    rt.tick = Duration::from_millis(1);
    crate::runtime::server_backup::save_night(rt).await.unwrap();
}

// Pod creation signals the simulated kubelet here. The test owns and reaps its process.
async fn kubelet(dir: &Path, interrupt: bool) {
    while !dir.join("start").exists() {
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    fs::remove_file(dir.join("start")).unwrap();
    // The worker starts with only the claims and the public chart settings.
    if interrupt {
        let bytes = fs::read(dir.join("night/app/server-updates/night")).unwrap();
        let input: Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(input["histories"]["old"], 1);
    }
    // Each pod has a fresh emptyDir. No local state or signing proof can leak into the next run.
    fs::remove_dir_all(dir.join("night/updater")).unwrap();
    let log = fs::File::create(dir.join("progress")).unwrap();
    // A hard pod death takes down the whole process tree. restic records the pod's actual
    // hostname in its lock independently of the logical --host given to a snapshot.
    let exe = std::env::current_exe().unwrap();
    let mut process = if interrupt {
        let mut cmd = tokio::process::Command::new("bwrap");
        cmd.args([
            "--unshare-uts",
            "--hostname",
            "synthetic-night",
            "--unshare-pid",
            "--die-with-parent",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--bind",
        ])
        .arg(dir)
        .arg(dir)
        .args(["--setenv", "TMPDIR"])
        .arg(dir)
        .arg("--")
        .arg(exe);
        cmd
    } else {
        tokio::process::Command::new(exe)
    };
    let mut worker = process
        .args(["--exact", "cluster::tests::night::worker", "--nocapture"])
        .env("NIGHT_TEST", dir)
        .stdin(Stdio::null())
        .stdout(log.try_clone().unwrap())
        .stderr(log)
        .kill_on_drop(true)
        .spawn()
        .unwrap();
    if dir.join("terminate").exists() {
        while !dir.join("locked").exists() {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        let result = Command::new("kill")
            .args(["-TERM", &worker.id().unwrap().to_string()])
            .status()
            .unwrap();
        assert!(result.success());
    }
    if interrupt {
        while !dir.join("dumping").exists() {
            assert!(
                worker.try_wait().unwrap().is_none(),
                "worker exited before interruption"
            );
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        worker.kill().await.unwrap();
        fs::write(dir.join("resume"), "").unwrap();
    }
    let ok = worker.wait().await.unwrap().success();
    fs::write(
        dir.join("finished"),
        if ok { "Succeeded" } else { "Failed" },
    )
    .unwrap();
}

async fn fixture(name: &str, separate: bool) -> (PathBuf, Arc<Runtime>) {
    let dir = installation(name);
    for folder in [
        "night/app/server-updates",
        "night/keys",
        "night/backups",
        "night/caddy-data",
        "night/updater",
        "night/updater-api",
    ] {
        fs::create_dir_all(dir.join(folder)).unwrap();
    }
    fs::write(dir.join("night/keys/key"), "service-fixture").unwrap();
    change_world(&dir, |w| {
        let spec = &mut w["objects"][APP]["spec"]["template"]["spec"];
        spec["securityContext"]["fsGroup"] = json!(10001);
        spec["containers"][0]["env"] =
            json!([{"name":"LUMEN_ORIGIN","value":"https://api.example.test"}]);
        spec["containers"][0]["volumeMounts"] = json!([{"name":"data","mountPath":"/data","subPath":"data"},{"name":"data","mountPath":"/service-keys","subPath":"keys"}]);
        let mut rest = spec["containers"].as_array_mut().unwrap().pop().unwrap();
        rest["name"] = json!(if separate {
            "rest-server"
        } else {
            "device-store"
        });
        rest["volumeMounts"] = json!([{"name":"third","mountPath":"/data"}]);
        let claim = json!({"name":"third","persistentVolumeClaim":{"claimName":"legacy"}});
        if separate {
            let (key, obj) = workload(
                "Deployment",
                "synthetic-backups",
                1,
                json!({"containers":[rest],"volumes":[claim]}),
            );
            w["objects"][key] = obj;
        } else {
            spec["containers"].as_array_mut().unwrap().push(rest);
            spec["volumes"].as_array_mut().unwrap().push(claim);
        }
        let updater = &mut w["objects"]["deployment/synthetic-updater"]["spec"]["template"]["spec"];
        updater["serviceAccountName"] = json!("synthetic-updater");
        updater["containers"][0]["env"] = json!([{"name":"LUMEN_UPDATER_TOKEN","value":"private-test-word"},{"name":"LUMEN_UPDATER_NAME","value":"synthetic"}]);
        updater["containers"][0]["volumeMounts"] =
            json!([{"name":"cfg","mountPath":"/etc/lumen-updater"}]);
        updater["volumes"] = json!([{"name":"cfg","configMap":{"name":"testing"}}]);
        w["server_key"] = json!("ab".repeat(32));
    });
    let mut rt = service(&dir);
    rt.tick = Duration::from_millis(40);
    take(&rt, &release(1, OLD)).await;
    let (host, key) = rt.backup_identity().unwrap();
    change_world(&dir, |w| {
        w["sheet"] = json!({"format":1,"target":{"endpoint":"https://destination.example.test","bucket":"test","prefix":"ours","access":"private-access","secret":"private-target","region":"test"},"host":host,"key":key,"repository":"a".repeat(64)});
    });
    let file = dir.join("bin/restic");
    fs::write(&file,format!(r#"#!/bin/sh
case "$7" in
cat) if [ "$8" = lock ]; then echo '{{"hostname":"synthetic-night"}}'; else echo '{{"id":"{0}"}}'; fi;;
list) if test -f lock; then echo '{0}'; fi;;
unlock) if test "$8" = --remove-all; then rm lock; fi;;
snapshots) echo '[]';;
esac"#,"a".repeat(64))).unwrap();
    fs::set_permissions(file, fs::Permissions::from_mode(0o755)).unwrap();
    target(&dir, false);
    (dir, Arc::new(rt))
}

fn path(dir: &Path) -> PathBuf {
    dir.join("root/updater/server-backup").join(format!(
        "{}.json",
        read_world(dir)["sheet"]["repository"].as_str().unwrap()
    ))
}
fn target(dir: &Path, locations: bool) {
    let state = json!({"format":1,"name":"test","cipher":"sealed-test","policy":{},"next":1,"retry":0,"probe_due":0,"warn_at":0,"phase":"ready","failed":false,"gaps":false,"probe_failed":false,"locations":locations});
    fs::write(path(dir), state.to_string()).unwrap();
}
fn state(dir: &Path) -> Value {
    serde_json::from_slice(&fs::read(path(dir)).unwrap()).unwrap()
}
async fn tick(rt: &Arc<Runtime>) {
    rt.backup_tick(Utc::now().timestamp()).await.unwrap();
}
async fn idle(rt: &Runtime) {
    tokio::time::timeout(Duration::from_secs(120), async {
        while rt.backups.lock().await.values().any(|j| !j.is_finished()) {
            tokio::time::sleep(Duration::from_millis(30)).await;
        }
    })
    .await
    .unwrap();
}
async fn running(rt: &Arc<Runtime>) -> Value {
    tick(rt).await;
    for _ in 0..2000 {
        let item =
            rt.browser_backup(json!({"action":"status"})).await["data"]["targets"][0].clone();
        if item["bytes"] == 123 {
            return item;
        }
        if item["running"] != true {
            break;
        }
        tokio::time::sleep(Duration::from_millis(30)).await;
    }
    panic!("no aggregate pod progress")
}

const TABLES: &[&str] = &[
    "users",
    "devices",
    "storage_backup_objects",
    "backup_snapshots",
    "mobile_push_tokens",
    "code_native_turns",
    "vault_versions",
    "shared_vault_versions",
    "tasks",
    "inbox_tasks",
    "inbox_task_edits",
    "inbox_draft_attachments",
];
// The same controller, clock and destination must recover after every interruption. Only the
// Kubernetes and repository boundaries are scripted here. The separate worker test uses both binaries.
#[tokio::test]
async fn night_recovery_table() {
    let start = "Der Sicherungspod konnte nicht starten.";
    let source = "Die Adresse oder ein Datenträger von Lumen wurde nicht gefunden.";
    let legacy = "Die Gerätesicherung läuft nicht auf dem Knoten von Lumen oder ist nicht bereit.";
    let failed = "Die Serversicherung konnte nicht abgeschlossen werden.";
    let mut wrong = vec![];
    for (fault, phase, error, delay) in [
        ("ImagePullBackOff", "failed", start, 900),
        ("ErrImageNeverPull", "failed", start, 900),
        ("reject", "failed", start, 900),
        ("quota", "quota", "", 900),
        ("full", "full", "", 900),
        ("origin", "failed", source, 900),
        (
            "mount",
            "failed",
            "Der Datenträger fehlt oder lässt sich nicht einhängen. /service-keys",
            900,
        ),
        (
            "extra",
            "failed",
            "Der Datenträger fehlt oder lässt sich nicht einhängen. /data/audio",
            900,
        ),
        ("other", "failed", legacy, 900),
        ("absent", "failed", legacy, 900),
        ("zero", "deferred", "", 0),
        ("busy", "deferred", "", 0),
        ("moved", "deferred", "", 0),
        ("gone", "deferred", "", 0),
        ("deleting", "deferred", "", 0),
        ("lost", "deferred", "", 0),
        ("once", "idle", "", 0),
        (
            "outage",
            "failed",
            "Der Cluster antwortet nicht. Lumen konnte die Sicherung nicht prüfen.",
            900,
        ),
        ("worker", "failed", source, 900),
        ("db", "failed", failed, 900),
        ("after", "failed", failed, 900),
        ("commit", "failed", failed, 900),
        ("cancel", "idle", "", 0),
        ("update", "deferred", "", 0),
        ("probe", "idle", "", 3600),
        ("hex", "idle", "", 0),
        ("url", "idle", "", 0),
        ("base64", "idle", "", 0),
        ("mounted", "idle", "", 0),
        ("dead", "idle", "", 0),
    ] {
        let (dir, mut rt) = fixture("night-table", true).await;
        if fault == "outage" {
            Arc::get_mut(&mut rt).unwrap().minute = Duration::from_secs(2);
        }
        let original = read_world(&dir)["objects"].clone();
        let success = matches!(fault, "hex" | "url" | "base64" | "mounted" | "dead");
        change_world(&dir, |w| {
            w["fault"] = json!(fault);
            let app = &mut w["objects"][APP];
            let api = &mut app["spec"]["template"]["spec"]["containers"][0];
            match fault {
                "hex" => w["server_key"] = json!("cd".repeat(32)),
                "url" => w["server_key"] = json!("Az_-".repeat(16)),
                "base64" => w["server_key"] = json!(BASE64_STANDARD.encode([255; 32])),
                "mounted" => api["volumeMounts"]
                    .as_array_mut()
                    .unwrap()
                    .push(json!({"name":"data","mountPath":"/data/audio","subPath":"recordings"})),
                "origin" => api["env"] = json!([]),
                "mount" => {
                    api["volumeMounts"].as_array_mut().unwrap().pop();
                }
                "extra" => api["volumeMounts"]
                    .as_array_mut()
                    .unwrap()
                    .push(json!({"name":"missing","mountPath":"/data/audio"})),
                "zero" => app["spec"]["replicas"] = json!(0),
                "busy" => app["metadata"]["annotations"][BUSY] = json!("someone"),
                "absent" => {
                    w["objects"]["deployment/synthetic-backups"]["spec"]["replicas"] = json!(0)
                }
                _ => {}
            }
        });
        let before = Utc::now().timestamp();
        if fault == "probe" {
            let mut s = state(&dir);
            s["phase"] = json!("probe");
            s["next"] = json!(before + 86400);
            fs::write(path(&dir), s.to_string()).unwrap();
        }
        if fault == "dead" {
            // A check or prune that died with the service left its exclusive lock.
            fs::write(dir.join("root/stale"), "").unwrap();
        }
        if success {
            healthy_run(&dir, &rt, before).await;
            if fault == "mounted" {
                let w = read_world(&dir);
                assert!(
                    w["manifest"]["spec"]["containers"][0]["volumeMounts"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .any(|m| m["mountPath"] == "/var/lib/lumen-updater/app/audio"
                            && m["subPath"] == "recordings")
                );
            }
        } else if matches!(
            fault,
            "cancel" | "update" | "lost" | "moved" | "gone" | "deleting" | "outage" | "once"
        ) {
            let item = running(&rt).await;
            match fault {
                "cancel" => assert_eq!(
                    rt.browser_backup(
                        json!({"action":"cancel","id":item["id"],"revision":item["revision"]})
                    )
                    .await["ok"],
                    true
                ),
                "update" => rt.stop_backups().await.unwrap(),
                _ => {
                    let api = fs::File::open(dir.join("world.json")).unwrap();
                    api.lock().unwrap();
                    change_world(&dir, |w| w["during"] = json!(fault));
                    api.unlock().unwrap();
                    if fault == "once" {
                        let night = tokio::time::timeout(Duration::from_secs(60), async {
                            loop {
                                api.lock_shared().unwrap();
                                let world = read_world(&dir);
                                api.unlock().unwrap();
                                if world["during"].is_null() {
                                    break world["night"].clone();
                                }
                                tokio::time::sleep(Duration::from_millis(30)).await;
                            }
                        })
                        .await
                        .unwrap();
                        if night.is_null() {
                            wrong.push((fault, "single read".into()));
                        }
                        healthy_run(&dir, &rt, before).await;
                        assert_eq!(read_world(&dir)["created"], 1);
                    }
                }
            }
        } else {
            tick(&rt).await;
        }
        if tokio::time::timeout(Duration::from_secs(60), idle(&rt))
            .await
            .is_err()
        {
            wrong.push((fault, "still waiting".into()));
            change_world(&dir, |w| w["during"] = Value::Null);
            rt.stop_backups().await.unwrap();
        }
        let s = state(&dir);
        let visible =
            rt.browser_backup(json!({"action":"status"})).await["data"]["targets"][0].clone();
        let time = s[if fault == "probe" {
            "probe_due"
        } else {
            "retry"
        }]
        .as_i64()
        .unwrap();
        let in_time = if delay == 0 {
            time == 0
        } else {
            (before + delay..=Utc::now().timestamp() + delay).contains(&time)
        };
        if s["phase"] != phase
            || visible["error"] != error
            || visible["failed"] != (phase == "failed")
            || visible["probe_failed"] != (fault == "probe")
            || !in_time
            || !read_world(&dir)["night"].is_null()
            || (fault == "quota" && dir.join("night/app/server-updates/night").exists())
            || dir.join("root/lock").exists()
            || (fault == "cancel" && s["next"].as_i64().unwrap() <= before)
            || (fault == "outage" && before + 1 > Utc::now().timestamp())
        {
            wrong.push((
                fault,
                format!(
                    "{} {} {} {}",
                    s["phase"], visible["error"], time, visible["probe_failed"]
                ),
            ));
        }
        if delay > 0 && in_time {
            let n = read_world(&dir)["created"].clone();
            tick(&rt).await;
            idle(&rt).await;
            if n != read_world(&dir)["created"] {
                wrong.push((fault, "early retry".into()));
            }
        }
        if success || fault == "once" {
            fs::remove_dir_all(dir).unwrap();
            continue;
        }
        change_world(&dir, |w| {
            w["objects"] = original;
            w["fault"] = Value::Null;
            w["during"] = Value::Null;
        });
        let now = s["next"]
            .as_i64()
            .unwrap()
            .max(Utc::now().timestamp() + 3601);
        healthy_run(&dir, &rt, now).await;
        fs::remove_dir_all(dir).unwrap();
    }
    assert!(wrong.is_empty(), "{wrong:?}");
}

async fn healthy_run(dir: &Path, rt: &Arc<Runtime>, now: i64) {
    let w = read_world(dir);
    let sheet = &w["sheet"];
    let rows:Vec<_>=["commit","db","before","after"].into_iter().enumerate().map(|(i,part)|
        json!({"id":format!("{i:064x}"),"hostname":sheet["host"],"time":Utc::now().to_rfc3339(),
        "tags":["lumen-server",format!("run:{}","a".repeat(64)),format!("part:{part}"),"night:today"]})).collect();
    fs::write(dir.join("root/rows"), json!(rows).to_string()).unwrap();
    fs::write(
        dir.join("root/stand"),
        json!({"format":1,"secret":w["server_key"],"release":sign(&release(1,OLD)),
         "database_bytes":0,"contract":{"files":0,"users":0},"missing":[]})
        .to_string(),
    )
    .unwrap();
    fs::write(dir.join("bin/restic"),format!(r#"#!/bin/sh
echo "$7" >> calls
case "$7" in
unlock) rm -f stale; if test "$8" = --remove-all; then rm lock; fi; exit;;
esac
if test -f stale; then exit 11; fi
case "$7" in
cat) if [ "$8" = lock ]; then echo '{{"hostname":"synthetic-night"}}'; else echo '{{"id":"{}"}}'; fi;;
list) if test -f lock; then echo '{}'; fi;;
snapshots) if test -f saved; then cat rows; else echo '[]'; fi;;
check) if test -f hold; then trap 'echo released > released; exit 1' TERM; for i in 1 2 3 4 5 6 7 8; do sleep 1; done; fi; test ! -f lock;;
prune) test ! -f lock;;
dump) cat stand;;
ls) echo '{{"type":"file","path":"/keys/key","size":1}}';;
esac
"#,sheet["repository"].as_str().unwrap(),"f".repeat(64))).unwrap();
    fs::write(path(dir).with_extension("prune"), "prune").unwrap();
    change_world(dir, |w| w["healthy"] = json!(true));
    if w["night"].is_null() {
        rt.backup_tick(now).await.unwrap();
    } else {
        fs::write(dir.join("root/saved"), "").unwrap();
        fs::write(dir.join("finished"), "Succeeded").unwrap();
    }
    idle(rt).await;
    let s = state(dir);
    assert!(
        s["phase"] == "idle" && s["last_probe"].is_number() && s["probe_failed"] == false,
        "{s}"
    );
    let calls = fs::read_to_string(dir.join("root/calls")).unwrap();
    assert!(calls.contains("check") && calls.contains("prune") && !dir.join("root/lock").exists());
    assert!(read_world(dir)["night"].is_null());
}

#[tokio::test]
async fn a_missed_daily_update_gets_the_next_hour_before_a_fresh_backup() {
    let (dir, rt) = fixture("night-turn", true).await;
    take(&rt, &release(2, NEW)).await;
    rt.download().await.unwrap();
    change_world(&dir, |w| w["active"] = json!(1));
    rt.change(|s| {
        s.mode = Mode::Automatic;
        s.hour = chrono::Timelike::hour(&Utc::now()) as u8;
        s.automatic_plan = true;
        s.attempted_day = "yesterday".into();
        s.outcome = "missed".into();
    })
    .unwrap();
    let timer = tokio::spawn(crate::scheduled(rt.clone()));
    tokio::time::timeout(Duration::from_secs(10), async {
        while rt.state.lock().unwrap().plan.is_none() {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .unwrap();
    timer.abort();
    let _ = timer.await;
    assert!(
        rt.backups.lock().await.is_empty(),
        "the next night went first again"
    );
    assert!(read_world(&dir)["night"].is_null());
    // The service may still be writing its last state here; what stays behind is a temporary folder.
    let _ = fs::remove_dir_all(dir);
}

#[tokio::test]
async fn a_scheduled_update_leaves_a_live_night_pod_alone_after_restart() {
    let (dir, rt) = fixture("night-before-update", true).await;
    let now = Utc::now().timestamp();
    change_world(&dir, |w| {
        w["night"] = json!({"metadata":{"annotations":{"org.lumen.backup":"a".repeat(64)}},"status":{"phase":"Running"}});
    });
    rt.change(|s| {
        s.automatic_plan = true;
        s.plan = crate::update_window::Window::new(
            "daily".into(),
            "signed".into(),
            None,
            now,
            now + 7200,
        );
    })
    .unwrap();
    let plan = rt.state.lock().unwrap().plan.clone().unwrap();
    tick(&rt).await;
    assert!(rt.backups.lock().await.is_empty());
    let manual = rt
        .browser_backup(json!({"action":"run","id":"a".repeat(64),"revision":0}))
        .await;
    assert_eq!(manual["ok"], false);
    assert_eq!(
        manual["error"],
        "Es läuft noch etwas. Versuch es danach noch einmal."
    );
    crate::execute_booking(&rt, &plan, true).await;
    assert_eq!(read_world(&dir)["night"]["status"]["phase"], "Running");
    assert_eq!(rt.status()["phase"], "waiting");
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_night_pod_on_a_dead_node_holds_no_update_back() {
    let (dir, rt) = fixture("night-lost-update", true).await;
    // Its kubelet cannot confirm the deletion, so the object stays, neither succeeded nor failed.
    change_world(&dir, |w| {
        w["night"] = json!({"metadata":{"annotations":{"org.lumen.backup":"a".repeat(64)}},"status":{"phase":"Running"}});
        w["during"] = json!("lost");
    });
    assert!(!rt.wait_for_backup().await.unwrap());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_terminating_backup_on_an_unreachable_node_no_longer_blocks_the_update() {
    let (dir, rt) = fixture("night-deleting-update", true).await;
    change_world(&dir, |w| {
        w["night"] = json!({
            "metadata":{"annotations":{"org.lumen.backup":"a".repeat(64)}},
            "status":{"phase":"Running","conditions":[{"type":"Ready","status":"False"}]}
        });
    });
    // Readiness alone cannot tell whether a backup is still working.
    assert!(rt.wait_for_backup().await.unwrap());
    change_world(&dir, |w| {
        w["night"]["metadata"]["deletionTimestamp"] = json!("2026-12-30T03:00:00Z");
    });
    assert!(!rt.wait_for_backup().await.unwrap());
    assert!(rt.status()["reason"].is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn night_an_update_during_the_check_releases_the_lock_and_defers_nothing() {
    let (dir, rt) = fixture("night-check", true).await;
    let now = Utc::now().timestamp();
    healthy_run(&dir, &rt, now).await;
    let mut s = state(&dir);
    s["probe_due"] = json!(now);
    fs::write(path(&dir), s.to_string()).unwrap();
    fs::write(dir.join("root/hold"), "").unwrap();
    fs::write(dir.join("root/calls"), "").unwrap();
    tick(&rt).await;
    tokio::time::timeout(Duration::from_secs(20), async {
        while !fs::read_to_string(dir.join("root/calls"))
            .unwrap()
            .contains("check")
        {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .unwrap();
    // The shell has to have set its trap.
    tokio::time::sleep(Duration::from_millis(300)).await;
    assert_eq!(state(&dir)["phase"], "probe");
    rt.stop_backups().await.unwrap();
    assert_eq!(state(&dir)["phase"], "idle");
    assert!(dir.join("root/released").exists());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn device_night_neither_publishes_nor_logs_the_access() {
    if std::env::var_os("LUMEN_TEST_RCLONE").is_none() {
        return;
    }
    let (dir, rt) = fixture("night-device", true).await;
    let key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
    change_world(&dir, |w| {
        w["sheet"]["format"] = json!(2);
        w["sheet"]["target"] = json!({"kind":"sftp","address":"destination.example.test","port":22,
          "access":"private-access","secret":"private-target","prefix":"ours","host_key":key,
          "fingerprint":lumen_ssh_host_key::fingerprint(key)});
    });
    fs::rename(path(&dir), path(&dir).with_extension("sftp")).unwrap();
    let status = running(&rt).await;
    assert_eq!(status["kind"], "sftp");
    let world = read_world(&dir);
    for value in [&world["manifest"], &world["log"], &status] {
        for private in [
            "private-target",
            "private-access",
            "destination.example.test",
            "sealed-test",
            key,
        ] {
            assert!(!value.to_string().contains(private));
        }
    }
    rt.stop_backups().await.unwrap();
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn night_both_volume_layouts_and_no_secrets() {
    for separate in [false, true] {
        let (dir, rt) = fixture("night-mounts", separate).await;
        change_world(&dir, |w| {
            let api = &mut w["objects"][APP]["spec"]["template"]["spec"]["containers"][0];
            api["securityContext"] = json!({"runAsUser":1234,"runAsGroup":4321});
            api["volumeMounts"].as_array_mut().unwrap().push(
                json!({"name":"data","mountPath":"/service-keys/meetings","subPath":"calls"}),
            );
            if !separate {
                api["env"] = json!([]);
                w["address"] = json!("https://api.example.test");
            }
        });
        running(&rt).await;
        let w = read_world(&dir);
        let p = &w["manifest"];
        let spec = &p["spec"];
        assert_eq!(spec["serviceAccountName"], "synthetic-updater");
        assert_eq!(spec["securityContext"]["fsGroup"], 10001);
        assert!(spec.to_string().contains("node-1"));
        assert!(spec.to_string().contains("legacy"));
        assert_eq!(spec["restartPolicy"], "Never");
        let c = &spec["containers"][0];
        assert_eq!(c["image"], w["updater_pod"]);
        assert_eq!(
            p["metadata"]["labels"]["app.kubernetes.io/component"],
            "night"
        );
        assert_eq!(c["securityContext"]["runAsUser"], 1234);
        assert_eq!(c["securityContext"]["runAsGroup"], 4321);
        assert!(
            c["volumeMounts"]
                .as_array()
                .unwrap()
                .iter()
                .any(|m| m["mountPath"] == "/var/lib/lumen-updater/keys/meetings"
                    && m["subPath"] == "calls")
        );
        assert_eq!(
            spec["volumes"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|v| v["persistentVolumeClaim"].is_object())
                .count(),
            2
        );
        assert_eq!(c["resources"]["requests"]["memory"], "512Mi");
        assert_eq!(c["resources"]["limits"]["memory"], "2Gi");
        for secret in [
            "private-test-word",
            "private-target",
            "private-access",
            "destination.example.test",
            "sealed-test",
            w["sheet"]["key"].as_str().unwrap(),
            w["server_key"].as_str().unwrap(),
        ] {
            assert!(!p.to_string().contains(secret));
            assert!(!w["log"].to_string().contains(secret));
        }
        assert!(mark(&w).is_null());
        rt.stop_backups().await.unwrap();
        assert!(read_world(&dir)["night"].is_null());
        fs::remove_dir_all(dir).unwrap();
    }
}
#[tokio::test]
async fn night_restart_resumes_and_a_dead_pod_backs_off() {
    let (dir, rt) = fixture("night-restart", true).await;
    // A hanging drop of an abandoned rehearsal database is not another target.
    rt.backups.lock().await.insert(
        rt.home.join("server-backup"),
        tokio::spawn(std::future::pending()),
    );
    running(&rt).await;
    for (_, job) in std::mem::take(&mut *rt.backups.lock().await) {
        job.abort();
        let _ = job.await;
    }
    let again = Arc::new(service(&dir));
    // The controller has no in-memory task yet. The pod still owns this target.
    let before = again.browser_backup(json!({"action":"status"})).await;
    let target = &before["data"]["targets"][0];
    let edit = again
        .browser_backup(json!({"action":"remove","id":target["id"],"revision":target["revision"]}))
        .await;
    assert_eq!(edit["ok"], false);
    change_world(&dir, |w| w["during"] = json!("once"));
    running(&again).await;
    let history = path(&dir).with_extension("histories");
    fs::write(
        dir.join("night/app/server-updates")
            .join(history.file_name().unwrap()),
        r#"{"checked":1}"#,
    )
    .unwrap();
    fs::write(dir.join("finished"), "Failed").unwrap();
    idle(&again).await;
    assert_eq!(read_world(&dir)["created"], 1);
    assert_eq!(fs::read_to_string(history).unwrap(), r#"{"checked":1}"#);
    assert_eq!(state(&dir)["failed"], true);
    assert!(state(&dir)["retry"].as_i64().unwrap() > Utc::now().timestamp() + 800);
    fs::remove_dir_all(dir).unwrap();
}
#[tokio::test]
async fn night_a_deferred_save_keeps_the_report_of_the_failed_one() {
    let (dir, rt) = fixture("night-deferred-report", false).await;
    let said = "Die Serversicherung konnte nicht abgeschlossen werden.";
    let mut before = state(&dir);
    before["failed"] = json!(true);
    before["error"] = json!(said);
    fs::write(path(&dir), before.to_string()).unwrap();
    change_world(&dir, |w| w["objects"][APP]["spec"]["replicas"] = json!(0));
    tick(&rt).await;
    idle(&rt).await;
    let after = state(&dir);
    assert_eq!(
        (&after["phase"], &after["failed"], &after["error"]),
        (&json!("deferred"), &json!(true), &json!(said))
    );
    // What the notice of the server is made from.
    let name = path(&dir).file_name().unwrap().to_str().unwrap().to_owned();
    let published = rt.root.join(format!("updater-api/backup-{name}"));
    let published: Value = serde_json::from_slice(&fs::read(published).unwrap()).unwrap();
    assert_eq!(published["failed"], true);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn night_app_down_or_claimed_blocks_and_ends_a_pod() {
    for down in [false, true] {
        let (dir, rt) = fixture("night-block", false).await;
        let block = |w: &mut Value| {
            if down {
                w["objects"][APP]["spec"]["replicas"] = json!(0);
            } else {
                w["objects"][APP]["metadata"]["annotations"][BUSY] =
                    json!(json!({"owner":"other"}).to_string());
            }
        };
        change_world(&dir, block);
        tick(&rt).await;
        idle(&rt).await;
        assert_eq!(state(&dir)["phase"], "deferred");
        assert!(read_world(&dir)["created"].is_null());
        change_world(&dir, |w| {
            w["objects"][APP]["spec"]["replicas"] = json!(1);
            w["objects"][APP]["metadata"]["annotations"] = json!({});
        });
        running(&rt).await;
        change_world(&dir, block);
        idle(&rt).await;
        assert!(read_world(&dir)["night"].is_null());
        assert_eq!(state(&dir)["phase"], "deferred");
        fs::remove_dir_all(dir).unwrap();
    }
}

#[tokio::test]
async fn night_update_and_person_stop_an_active_save() {
    let (dir, rt) = fixture("night-cancel", false).await;
    let item = running(&rt).await;
    let answer = rt
        .browser_backup(json!({"action":"cancel","id":item["id"],"revision":item["revision"]}))
        .await;
    assert_eq!(answer["ok"], true);
    assert!(read_world(&dir)["night"].is_null());
    target(&dir, false);
    give(&rt, &release(2, NEW)).await.unwrap();
    rt.download().await.unwrap();
    running(&rt).await;
    let pin = rt.status()["offer"].as_str().unwrap().to_owned();
    crate::perform(
        &rt,
        crate::Request::Schedule {
            offer: pin,
            start: None,
            confirmed: true,
        },
        rt.observe().await,
    )
    .await
    .unwrap();
    assert_eq!(state(&dir)["phase"], "deferred");
    assert!(read_world(&dir)["night"].is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn night_rejects_a_database_pod_still_running_the_previous_image() {
    let (dir, rt) = fixture("night-rollout", true).await;
    change_world(&dir, |w| w["old_pod"] = json!(true));
    tick(&rt).await;
    idle(&rt).await;
    assert!(read_world(&dir)["created"].is_null());
    assert_eq!(state(&dir)["failed"], true);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn night_no_origin_no_transfer_and_no_cluster_restore() {
    let (dir, rt) = fixture("night-address", false).await;
    change_world(&dir, |w| {
        w["objects"][APP]["spec"]["template"]["spec"]["containers"][0]["env"] = json!([])
    });
    tick(&rt).await;
    idle(&rt).await;
    assert_eq!(state(&dir)["failed"], true);
    assert!(read_world(&dir)["created"].is_null());
    assert_eq!(
        rt.browser_backup(json!({"action":"availability"})).await["data"]["available"],
        false
    );
    fs::remove_dir_all(dir).unwrap();
}

pub(super) static DATABASE: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

#[tokio::test]
async fn night_real_database_and_repository_both_keys_and_storage_switch() {
    let (Ok(pg), Ok(restic)) = (
        std::env::var("LUMEN_TEST_POSTGRES"),
        std::env::var("LUMEN_TEST_RESTIC"),
    ) else {
        return;
    };
    let _db = DATABASE.lock().await;
    let (dir, rt) = fixture("night-live", true).await;
    let world = json!({"postgres":pg});
    let mut sql = String::new();
    for table in TABLES {
        sql += &format!("CREATE TABLE {table}(id text);");
    }
    sql+="CREATE TABLE schema_migrations(version integer); INSERT INTO schema_migrations VALUES(1);
    CREATE TABLE storage_targets(id text,kind text,name text,config_cipher text);
    INSERT INTO storage_targets VALUES('outside','s3','Bucket','sealed');
    CREATE TABLE storage_objects(target_id text,key text,size bigint,sha256 text,header bytea);
    INSERT INTO storage_objects VALUES('outside','one',4,encode(sha256('test'::bytea),'hex'),NULL);
    CREATE TABLE files(storage_target text,storage_key text,id text,name text,size bigint,sha256 text);
    INSERT INTO files SELECT target_id,key,key,key,size,sha256 FROM storage_objects;";
    if query(
        &world,
        "SELECT to_regclass('public.schema_migrations') IS NULL",
    )
    .unwrap()
        == "t"
    {
        query(&world, &sql).unwrap();
    }
    let file = dir.join("bin/restic");
    fs::write(
        &file,
        format!(
            r#"#!/bin/sh
export RESTIC_REPOSITORY='{0}/repository'
echo "$7" >> '{0}/commands'
if [ -f '{0}/stop-part' ]; then
    part=$(cat '{0}/stop-part')
    case "$*" in
        *"part:$part"*) touch '{0}/dumping'; exec sleep 60;;
    esac
fi
exec '{restic}' "$@"
"#,
            dir.display()
        ),
    )
    .unwrap();
    let key = read_world(&dir)["sheet"]["key"].clone();
    let call = |args: &[&str]| {
        let out = Command::new(&restic)
            .env("RESTIC_PASSWORD", key.as_str().unwrap())
            .env("RESTIC_REPOSITORY", dir.join("repository"))
            .args(["--json", "--no-cache"])
            .args(args)
            .output()
            .unwrap();
        assert!(out.status.success());
        serde_json::from_slice::<Value>(&out.stdout).unwrap()
    };
    call(&["init"]);
    let id = call(&["cat", "config"])["id"].clone();
    fs::remove_file(path(&dir)).unwrap();
    change_world(&dir, |w| {
        w["postgres"] = json!(pg);
        w["live"] = json!(true);
        w["sheet"]["repository"] = id;
    });
    let histories = path(&dir).with_extension("histories");
    fs::write(&histories, "{\"old\":1}").unwrap();
    // One truncated database stream and two hard deaths just as restic starts taking that part.
    for part in ["db", "after", "commit"] {
        target(&dir, false);
        if part == "db" {
            fs::write(dir.join("interrupt"), "").unwrap();
        } else {
            fs::write(dir.join("stop-part"), part).unwrap();
        }
        tick(&rt).await;
        tokio::time::timeout(Duration::from_secs(90), kubelet(&dir, true))
            .await
            .unwrap();
        idle(&rt).await;
        fs::remove_file(dir.join("dumping")).unwrap();
        if part != "db" {
            fs::remove_file(dir.join("stop-part")).unwrap();
        }
        assert_eq!(state(&dir)["failed"], true);
        assert!(state(&dir)["retry"].as_i64().unwrap() > Utc::now().timestamp());
        assert!(
            call(&["snapshots", "--tag", "part:commit"])
                .as_array()
                .unwrap()
                .is_empty()
        );
        assert!(read_world(&dir)["night"].is_null());
    }
    for (i, with_storage) in [false, true, true].into_iter().enumerate() {
        let secret = if i == 1 {
            BASE64_STANDARD.encode([255; 32])
        } else if i == 2 {
            "Az_-".repeat(16)
        } else {
            "cd".repeat(32)
        };
        change_world(&dir, |w| w["server_key"] = json!(secret));
        target(&dir, with_storage);
        if with_storage {
            let mut t = state(&dir);
            t["manual"] = json!(format!("manual-{i}"));
            fs::write(path(&dir).with_extension("prune"), "prune").unwrap();
            fs::write(path(&dir), t.to_string()).unwrap();
        }
        let now = Utc::now().timestamp() + if i == 2 { 32 * 86400 } else { 0 };
        rt.backup_tick(now).await.unwrap();
        tokio::time::timeout(Duration::from_secs(90), kubelet(&dir, false))
            .await
            .unwrap();
        idle(&rt).await;
        let saved = state(&dir);
        assert_eq!(
            saved["phase"],
            "idle",
            "{:?} {:?}",
            saved["error"],
            fs::read_to_string(dir.join("progress"))
        );
        assert!(saved["last_probe"].is_number() && saved["probe_failed"] == false);
        assert_eq!(saved["gaps"], !with_storage);
        assert_eq!(read_world(&dir)["fetched"] == true, with_storage);
        let rows = call(&["snapshots", "--tag", "part:commit"]);
        let last = rows
            .as_array()
            .unwrap()
            .iter()
            .find(|r| {
                r["tags"]
                    .as_array()
                    .unwrap()
                    .contains(&json!(if with_storage {
                        format!("night:manual-{i}")
                    } else {
                        "night:today".to_string()
                    }))
            })
            .unwrap();
        let config = call(&["dump", last["id"].as_str().unwrap(), "/stand.json"]);
        assert_eq!(config["origin"], "https://api.example.test");
        assert!(!saved["left"].as_array().unwrap().contains(&json!("proton")));
        assert_eq!(config["secret"], secret);
        assert_eq!(config.get("outside") == Some(&json!(true)), with_storage);
        if with_storage {
            let size = last["tags"]
                .as_array()
                .unwrap()
                .iter()
                .find_map(|t| t.as_str()?.strip_prefix("size:")?.parse::<u64>().ok())
                .unwrap();
            assert!(size >= config["database_bytes"].as_u64().unwrap() + 4 + 15);
        }
        assert!(!read_world(&dir)["manifest"].to_string().contains(&secret));
        assert!(
            !fs::read_to_string(dir.join("progress"))
                .unwrap()
                .contains(&secret)
        );
        assert!(read_world(&dir)["night"].is_null());
        assert_eq!(
            query(
                &world,
                "SELECT count(*) FROM pg_database WHERE datname LIKE 'lumen_probe_%'"
            )
            .unwrap(),
            "0"
        );
        assert_eq!(fs::read_to_string(&histories).unwrap(), "{}");
        assert_eq!(
            fs::read_dir(dir.join("repository/locks")).unwrap().count(),
            0
        );
    }
    let log = fs::read_to_string(dir.join("commands")).unwrap();
    assert_eq!(log.lines().filter(|&l| l == "check").count(), 3);
    assert!(log.contains("forget"));
    assert_eq!(log.lines().filter(|&l| l == "prune").count(), 2);
    assert!(log.contains("find"));
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn night_term_releases_the_writer() {
    let (dir, rt) = fixture("night-term", true).await;
    change_world(&dir, |w| w["live"] = json!(true));
    fs::write(dir.join("terminate"), "").unwrap();
    let file = dir.join("bin/restic");
    let script = fs::read_to_string(&file).unwrap();
    fs::write(
        &file,
        format!(
            r#"#!/bin/sh
if [ "$PWD" = "{0}/night" ]; then
    trap 'echo released > "{0}/released"; exit 1' TERM
    echo held > "{0}/locked"
    for i in 1 2 3 4 5; do sleep 1; done
    exit 1
fi
{script}"#,
            dir.display()
        ),
    )
    .unwrap();
    tick(&rt).await;
    tokio::time::timeout(Duration::from_secs(8), kubelet(&dir, false))
        .await
        .unwrap();
    idle(&rt).await;
    assert!(dir.join("released").exists());
    assert!(read_world(&dir)["night"].is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn night_a_foreign_reader_keeps_every_lock() {
    let (dir, rt) = fixture("night-readers", true).await;
    let file = dir.join("bin/restic");
    fs::write(&file,format!(r#"#!/bin/sh
case "$7" in
cat) if test "$8" = config; then echo '{{"id":"{0}"}}'; elif test "$9" = "{1}"; then echo '{{"hostname":"reader"}}'; else echo '{{"hostname":"synthetic-night"}}'; fi;;
list) echo {0}; echo {1};;
unlock) if test "$8" = --remove-all; then touch removed; fi;;
snapshots) echo '[]';;
esac"#,"a".repeat(64),"b".repeat(64))).unwrap();
    running(&rt).await;
    rt.stop_backups().await.unwrap();
    assert!(!dir.join("root/removed").exists());
    fs::remove_dir_all(dir).unwrap();
}
