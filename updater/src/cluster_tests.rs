//! The cluster platform against a stand-in `kubectl`: a small script that hands each call to this test program, which
//! keeps a pretend cluster in a file. With `LUMEN_TEST_POSTGRES=<container>` the database steps go to a real Postgres
//! in that container (`postgres`, user `lumen`), so that their SQL is proven here too.

use super::*;
use crate::{
    model::{Envelope, Images, Mode},
    runtime::Config,
};
use base64::{Engine, prelude::BASE64_STANDARD};
use chrono::Utc;
use ring::signature::{Ed25519KeyPair, KeyPair};
use std::{io::Write as _, os::unix::fs::PermissionsExt, path::PathBuf, sync::Arc};

const REASON: &str =
    r#"Lumen-Update-Reason: {"de":"Die Datenbank ist zu alt.","en":"The database is too old."}"#;

fn digest_text(tag: &str) -> String {
    tag.repeat(32)
}

fn image(part: &str, tag: &str) -> String {
    let registry = if part == "postgres" {
        "docker.io/library"
    } else {
        "example.test/lumen"
    };
    format!("{registry}/{part}@sha256:{}", digest_text(tag))
}

/// The images of a release by their tags: api, web, code runtime, database, rest, update service.
fn images_of(tags: [&str; 6]) -> Images {
    let [api, web, code, db, rest, updater] = tags;
    [
        ("api", image("api", api)),
        ("web", image("web", web)),
        ("code_runtime", image("code", code)),
        ("db", image("postgres", db)),
        ("rest", image("rest", rest)),
        ("updater", image("updater", updater)),
    ]
    .into_iter()
    .map(|(role, image)| (role.into(), image))
    .collect()
}

const OLD: [&str; 6] = ["a1", "b1", "c1", "d1", "e1", "f1"];
const NEW: [&str; 6] = ["a2", "b2", "c2", "d1", "e1", "f1"];

fn release(sequence: u64, tags: [&str; 6]) -> Release {
    Release {
        format: 2,
        sequence,
        version: format!("1.{sequence}"),
        revision: "0".repeat(40),
        expires: Utc::now().timestamp() + 80_000,
        schema: 1,
        notes: String::new(),
        images: images_of(tags),
        bridges: None,
    }
}

fn keys() -> Ed25519KeyPair {
    Ed25519KeyPair::from_seed_unchecked(&[7; 32]).unwrap()
}

fn sign(release: &Release) -> Envelope {
    let payload = serde_json::to_vec(release).unwrap();
    Envelope {
        signature: BASE64_STANDARD.encode(keys().sign(&payload).as_ref()),
        payload: BASE64_STANDARD.encode(payload),
    }
}

// The pretend cluster.

const APP: &str = "statefulset/synthetic-app";
const BUSY: &str = "org.lumen.busy";
const OTHER: &str =
    r#"{"owner":"backup-7","operation":"backup","since":"2026-12-27T09:30:00Z","id":"another"}"#;

fn mark(world: &Value) -> &Value {
    &world["objects"][APP]["metadata"]["annotations"][BUSY]
}

fn read_world(dir: &Path) -> Value {
    serde_json::from_slice(&fs::read(dir.join("world.json")).unwrap()).unwrap()
}

fn write_world(dir: &Path, world: &Value) {
    fs::write(dir.join("world.json"), serde_json::to_vec(world).unwrap()).unwrap();
}

fn change_world(dir: &Path, change: impl FnOnce(&mut Value)) {
    let mut world = read_world(dir);
    change(&mut world);
    write_world(dir, &world);
}

fn workload(kind: &str, name: &str, replicas: u32, spec: Value) -> (String, Value) {
    let template = json!({"metadata": {"labels": {"app": name}}, "spec": spec});
    let spec = if kind == "CronJob" {
        json!({"jobTemplate": {"spec": {"template": template}}})
    } else {
        json!({"replicas": replicas, "selector": {"matchLabels": {"app": name}}, "template": template})
    };
    (
        format!("{}/{name}", kind.to_lowercase()),
        json!({"kind": kind, "metadata": {"name": name}, "spec": spec}),
    )
}

fn pretend(tags: [&str; 6]) -> Value {
    let images = images_of(tags);
    let c = |name: &str, role: &str| json!({"name": name, "image": images[role]});
    let api = json!({"name": "api", "image": images["api"],
        "volumeMounts": [{"name": "data", "mountPath": "/data"}]});
    let objects: serde_json::Map<String, Value> = [
        workload("StatefulSet", "synthetic-app", 1, json!({
            "initContainers": [c("migrate", "api")],
            "containers": [api, c("worker", "api"), c("web", "web"), c("code-runtime", "code_runtime"), c("rest", "rest")],
            "securityContext": {"runAsUser": 10001}, "imagePullSecrets": [{"name": "registry"}],
            "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "data"}}],
        })),
        workload("StatefulSet", "synthetic-db", 1, json!({"containers": [c("postgres", "db")]})),
        workload("CronJob", "synthetic-check", 0, json!({"containers": [c("check", "api")]})),
        // It runs an older image and is left alone.
        workload("Deployment", "synthetic-diagnostics", 1, json!({"containers": [{"name": "d", "image": image("api", "a0")}]})),
        workload("Deployment", "synthetic-updater", 1, json!({"containers": [c("updater", "updater")]})),
    ]
    .into_iter()
    .collect();
    let mut objects = Value::Object(objects);
    objects[APP]["metadata"]["resourceVersion"] = json!("v0");
    objects["service/synthetic-web"] =
        json!({"kind": "Service", "spec": {"selector": {"app": "synthetic-app"}}});
    json!({
        "updater_pod": images["updater"], "objects": objects, "calls": 0, "log": [], "violations": [], "broken": [], "marker": false,
        "active": 0, "free": 90_000_000u64, "pg_dump": false,
        "databases": {"lumen": digest_text(tags[0])},
    })
}

fn digest_in(world: &Value, object: &str, container: &str) -> String {
    let object = &world["objects"][object];
    let spec = &object
        .pointer(pod_spec(object["kind"].as_str().unwrap()))
        .unwrap();
    let found = containers(spec, "containers")
        .find(|c| c["name"] == container)
        .unwrap();
    digest_of(found["image"].as_str().unwrap()).unwrap().into()
}

fn replicas_of(world: &Value, object: &str) -> u64 {
    world["objects"][object]["spec"]["replicas"]
        .as_u64()
        .unwrap()
}

fn broken(world: &Value, spec: &Value) -> bool {
    ["initContainers", "containers"]
        .into_iter()
        .flat_map(|list| containers(spec, list))
        .any(|c| {
            world["broken"].as_array().unwrap().iter().any(|tag| {
                c["image"]
                    .as_str()
                    .unwrap()
                    .ends_with(&digest_text(tag.as_str().unwrap()))
            })
        })
}

/// The pod a workload runs, with the state its images give it.
fn pod_of(world: &Value, object: &Value) -> Value {
    let name = object["metadata"]["name"].as_str().unwrap();
    let mut spec = object["spec"]["template"]["spec"].clone();
    let bad = broken(world, &spec) || world["stuck"] == name;
    spec["nodeName"] = json!("node-1");
    let status = |c: &Value| {
        if bad {
            json!({"name": c["name"], "restartCount": 5, "state": {"waiting": {"reason": "CrashLoopBackOff"}}})
        } else {
            json!({"name": c["name"], "restartCount": 0, "imageID": "x", "state": {"running": {}}})
        }
    };
    let statuses: Vec<Value> = containers(&spec, "containers").map(status).collect();
    json!({
        "metadata": {"name": format!("{name}-0"), "labels": {"app": name}},
        "spec": spec,
        "status": {"conditions": [{"type": "Ready", "status": if bad {"False"} else {"True"}}],
            "containerStatuses": statuses},
    })
}

fn running_pods(world: &Value, app: &str) -> Vec<Value> {
    let mut pods: Vec<_> = world["objects"]
        .as_object()
        .unwrap()
        .values()
        .filter(|o| {
            o["spec"]["selector"]["matchLabels"]["app"] == app && o["spec"]["replicas"] != 0
        })
        .map(|o| pod_of(world, o))
        .collect();
    if app == "synthetic-updater"
        && let Some(target) = pods.first_mut()
        && target["spec"]["containers"][0]["image"] != world["updater_pod"]
    {
        target["metadata"]["name"] = json!("synthetic-updater-1");
        let mut live = world["objects"]["deployment/synthetic-updater"].clone();
        live["spec"]["template"]["spec"]["containers"][0]["image"] = world["updater_pod"].clone();
        pods.push(pod_of(world, &live));
    }
    pods
}

/// A real `psql` in the container the world names; `None` without one.
fn postgres_output(world: &Value, args: &[String], input: &[u8]) -> Option<std::process::Output> {
    let container = world["postgres"].as_str()?;
    let mut child = std::process::Command::new("/usr/bin/docker")
        .args(["exec", "-i", container])
        .args(args)
        .env_clear()
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .unwrap();
    let _ = child.stdin.take().unwrap().write_all(input);
    child.wait_with_output().ok()
}
fn real_psql(world: &Value, args: &[String], input: &[u8]) -> Option<(i32, String, String)> {
    let output = postgres_output(world, args, input)?;
    Some((
        output.status.code().unwrap_or(1),
        String::from_utf8(output.stdout).unwrap(),
        String::from_utf8_lossy(&output.stderr).into(),
    ))
}

fn query(world: &Value, sql: &str) -> Option<String> {
    let args = [
        "psql",
        "-X",
        "-q",
        "-At",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "lumen",
        "-d",
        "lumen",
    ];
    let mut args: Vec<String> = args.map(str::to_owned).to_vec();
    args.extend(["-c".into(), sql.into()]);
    let (code, out, err) = real_psql(world, &args, b"")?;
    assert_eq!(code, 0, "{err}");
    Some(out.trim().into())
}

/// Which version's migration the database has seen.
fn migrated(world: &Value) -> String {
    query(world, "SELECT by FROM migrated")
        .unwrap_or_else(|| world["databases"]["lumen"].as_str().unwrap().into())
}

fn database(world: &mut Value, command: &[String], input: &[u8]) -> (i32, String, String) {
    if replicas_of(world, "statefulset/synthetic-db") == 0 {
        return (1, String::new(), "no pod".into());
    }
    let (sql, named) = if command[0] == "sh" {
        let n = command.len();
        (command[n - 2].clone(), command[n - 1].clone())
    } else {
        let named = command.last().unwrap().strip_prefix("booking=").unwrap();
        (String::from_utf8(input.to_vec()).unwrap(), named.to_owned())
    };
    let step = if sql.contains("CREATE DATABASE") {
        2
    } else if sql.contains("RENAME TO") {
        3
    } else {
        1
    };
    if step > 1 && replicas_of(world, "statefulset/synthetic-app") != 0 {
        world["violations"]
            .as_array_mut()
            .unwrap()
            .push(json!(format!("step {step} with the application running")));
    }
    if step == 2 && migrated(world) != digest_in(world, "statefulset/synthetic-app", "api") {
        world["violations"]
            .as_array_mut()
            .unwrap()
            .push(json!("a copy of data another version migrated"));
    }
    if let Some(mut real) = real_psql(world, command, input) {
        // A pg_dump of the world's own.
        if step == 1 && world["pg_dump"] == true {
            real.1 = real.1.replace("\"pg_dump\" : false", "\"pg_dump\" : true");
        }
        return real;
    }
    let booking = named;
    if step == 2 && world["full_at_copy"] == true {
        return (3, String::new(), "ERROR: no space left on device".into());
    }
    // A session that stays on `lumen`: the copy and the renaming refuse.
    if let Some(left @ 1..) = world["in_use"].as_u64()
        && step == 2
    {
        world["in_use"] = json!(left - 1);
        if left == 1 && world["interrupt_after_refusal"] == true {
            world["dead"] = json!(true);
        }
        let said = "ERROR:  database \"lumen\" is being accessed by other users";
        return (3, String::new(), said.into());
    }
    let missing = world["lost_copy"] == true;
    let databases = world["databases"].as_object_mut().unwrap();
    let (copy, failed) = (
        format!("lumen_update_{booking}_before"),
        format!("lumen_update_{booking}_failed"),
    );
    match step {
        1 => {
            databases.retain(|name, _| name == "lumen" || name.contains(&booking));
            let dump = world["pg_dump"] == true;
            (
                0,
                format!("{{\"bytes\" : 1000, \"pg_dump\" : {dump}}}\n"),
                String::new(),
            )
        }
        2 => {
            let data = databases["lumen"].clone();
            databases.insert(copy, data);
            (0, "copied\n".into(), String::new())
        }
        _ => {
            if missing {
                databases.remove(&copy);
            }
            if !(databases.contains_key(&failed) && !databases.contains_key(&copy)) {
                let Some(data) = databases.remove(&copy) else {
                    return (
                        3,
                        String::new(),
                        "ERROR: there is no whole copy to go back to".into(),
                    );
                };
                let lumen = databases.insert("lumen".into(), data).unwrap();
                databases.insert(failed, lumen);
            }
            (0, "restored\n".into(), String::new())
        }
    }
}

fn answer_call(
    world: &mut Value,
    verb: &str,
    args: &[String],
    input: &[u8],
) -> (i32, String, String) {
    let ok = |out: String| (0, out, String::new());
    let fail = |err: &str| (1, String::new(), err.to_owned());
    match verb {
        "get" => {
            let what = args[0].as_str();
            let said = if what == "pods" {
                let app = args[2].strip_prefix("app=").unwrap();
                json!({"items": running_pods(world, app)})
            } else if what == "pod/synthetic-update-pull" {
                let mut pod = world["pull"].clone();
                if world["evicted"] == true {
                    pod["status"] = json!({"phase": "Failed", "reason": "Evicted"});
                    return ok(pod.to_string());
                }
                let statuses: Vec<Value> = containers(&pod["spec"], "containers")
                    .map(|c| {
                        if broken(world, &json!({"containers": [c]})) && world["unpullable"] == true {
                            json!({"name": c["name"], "state": {"waiting": {"reason": "ErrImagePull"}}})
                        } else {
                            let state = if c["name"] == "engine" {
                                json!({"terminated": {"exitCode": 0}})
                            } else {
                                json!({"waiting": {"reason": "RunContainerError"}})
                            };
                            json!({"name": c["name"], "state": state})
                        }
                    })
                    .collect();
                pod["status"] = json!({"containerStatuses": statuses});
                pod
            } else if let Some(name) = what.strip_prefix("pod/") {
                let app = name.strip_suffix("-0").unwrap();
                match running_pods(world, app).pop() {
                    Some(pod) => pod,
                    None => return fail("NotFound"),
                }
            } else if what.contains(',') {
                let items: Vec<&Value> = world["objects"]
                    .as_object()
                    .unwrap()
                    .values()
                    .filter(|o| {
                        what.contains(&format!("{}s", o["kind"].as_str().unwrap().to_lowercase()))
                    })
                    .collect();
                json!({"items": items})
            } else {
                match world["objects"].get(what) {
                    Some(object) => object.clone(),
                    None => return fail("NotFound"),
                }
            };
            if what == "statefulsets,deployments" && world["finish_elsewhere"].take() == true {
                world["objects"]["statefulset/synthetic-db"]["spec"]["template"]["spec"]["containers"]
                    [0]["image"] = json!(image("postgres", "d9"));
                world["objects"][APP]["metadata"]["annotations"] = json!({});
                world["objects"][APP]["metadata"]["resourceVersion"] = json!("released");
            }
            ok(said.to_string())
        }
        "patch" => {
            let (object, patch) = (args[0].clone(), &args[3]);
            let dry = args.iter().any(|a| a == "--dry-run=server");
            let ops: Vec<Value> = serde_json::from_str(patch).unwrap();
            let path = ops.last().unwrap()["path"].as_str().unwrap().to_owned();
            // A competing writer gets in after the read, just before the API evaluates the patch.
            if object == APP && path.starts_with("/metadata/annotations") {
                let race = if ops[1]["op"] == "remove" {
                    if world["pull_running"] == true {
                        world["violations"]
                            .as_array_mut()
                            .unwrap()
                            .push(json!("released while pulling"));
                    }
                    if world["cannot_release"] == true {
                        return fail("temporarily unavailable");
                    }
                    "race_release"
                } else {
                    "race_claim"
                };
                if world[race].take() == true {
                    world["objects"][APP]["metadata"]["annotations"][BUSY] = json!(OTHER);
                    world["objects"][APP]["metadata"]["resourceVersion"] = json!("rival");
                }
            }
            if object == "deployment/synthetic-updater"
                && world["refuse_return"] == true
                && ops[1]["value"] != image("updater", "f2")
            {
                return fail("temporarily unavailable");
            }
            let mut changed = world["objects"][&object].clone();
            for op in &ops {
                let path = op["path"].as_str().unwrap();
                if op["op"] == "add" || op["op"] == "remove" {
                    let (parent, key) = path.rsplit_once('/').unwrap();
                    let Some(map) = changed.pointer_mut(parent).and_then(Value::as_object_mut)
                    else {
                        return fail("no such parent");
                    };
                    if op["op"] == "add" {
                        map.insert(key.into(), op["value"].clone());
                    } else if map.remove(key).is_none() {
                        return fail("no such key");
                    }
                    continue;
                }
                let Some(target) = changed.pointer_mut(path) else {
                    return fail("no such path");
                };
                if op["op"] == "test" {
                    if *target != op["value"] {
                        return fail("test failed");
                    }
                } else if op["op"] == "replace" {
                    *target = op["value"].clone();
                } else {
                    return fail("unknown patch");
                }
            }
            if dry {
                return ok(String::new());
            }
            let image = path.ends_with("/image");
            // What a later version may change beside the image.
            if world["adds"] == true && image {
                let at = if object.starts_with("cronjob/") {
                    "/spec/jobTemplate/spec/template"
                } else {
                    "/spec/template"
                };
                let template = changed.pointer_mut(at).unwrap();
                template["metadata"]["annotations"] = json!({"added": "yes"});
                template["spec"]["containers"][0]["env"] = json!([{"name": "ADDED", "value": "1"}]);
            }
            // GitOps that heals by itself sets the replicas back at once.
            if world["heals"] == true
                && object == "statefulset/synthetic-app"
                && path == "/spec/replicas"
                && ops[1]["value"] == 0
            {
                changed["spec"]["replicas"] = json!(1);
            }
            // Somebody else writes over the image of this service right after it did.
            if world["rewrites"] == true && image && object == "deployment/synthetic-updater" {
                *changed.pointer_mut(&path).unwrap() = json!(format!(
                    "example.test/lumen/updater@sha256:{}",
                    digest_text("f4")
                ));
            }
            if (image || path.ends_with("/template"))
                && (object == "statefulset/synthetic-app" || object == "statefulset/synthetic-db")
                && replicas_of(world, &object) != 0
            {
                world["violations"]
                    .as_array_mut()
                    .unwrap()
                    .push(json!(format!("{object} changed while it runs")));
            }
            if object == APP {
                changed["metadata"]["resourceVersion"] = json!(format!("v{}", world["calls"]));
                if changed["metadata"]["annotations"] == json!({}) {
                    changed["metadata"]
                        .as_object_mut()
                        .unwrap()
                        .remove("annotations");
                }
            }
            world["objects"][&object] = changed;
            // The application migrates the database when it starts; a migration only ever goes forward, so an older
            // version leaves what a newer one wrote.
            if object == "statefulset/synthetic-app"
                && path == "/spec/replicas"
                && ops[1]["value"] == 1
            {
                let by = digest_in(world, &object, "api");
                if by == digest_text("a2") {
                    world["executions"] = json!(world["executions"].as_u64().unwrap_or(0) + 1);
                }
                let sql = format!("UPDATE migrated SET by = '{by}' WHERE by < '{by}'");
                if query(world, &sql).is_none()
                    && world["databases"]["lumen"].as_str() < Some(by.as_str())
                {
                    world["databases"]["lumen"] = json!(by);
                }
            }
            // Kubernetes ends the old update service once a new one is ready.
            if image && object == "deployment/synthetic-updater" {
                if digest_in(world, &object, "updater") == digest_text("f2") {
                    world["renewals"] = json!(world["renewals"].as_u64().unwrap_or_default() + 1);
                }
                let spec = world["objects"][&object]["spec"]["template"]["spec"].clone();
                if !broken(world, &spec) && world["renews"] == true {
                    world["updater_pod"] = spec["containers"][0]["image"].clone();
                    world["ends"] = json!(true);
                }
            }
            ok(String::new())
        }
        "exec" => {
            let at = usize::from(args[0] == "-i");
            let pod = args[at].clone();
            let command = &args[args.iter().position(|a| a == "--").unwrap() + 1..];
            if command.iter().any(|c| c == "psql") {
                return database(world, command, input);
            }
            let app = pod.strip_suffix("-0").unwrap();
            if running_pods(world, app)
                .first()
                .is_none_or(|p| p["status"]["conditions"][0]["status"] != "True")
            {
                return fail("container not running");
            }
            match command[0].as_str() {
                "printenv" => ok("/data/server-updates/control.sock\n".into()),
                "sh" => {
                    world["marker"] = json!(command[2].contains("echo update"));
                    world["marks"] = json!(world["marks"].as_u64().unwrap_or(0) + 1);
                    ok(String::new())
                }
                "df" => ok(format!(
                    "Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/x 1 1 {} 1% /var/lib/postgresql\n",
                    world["free"]
                )),
                _ => match command[2].as_str() {
                    "server-backup" => {
                        world["clock"] = serde_json::from_slice(input).unwrap();
                        ok(json!({"next":world["hour_start"]}).to_string())
                    }
                    "protocol" => ok("1\n".into()),
                    "active" => ok(format!("{}\n", world["active"])),
                    _ => ok(String::new()),
                },
            }
        }
        "logs" => {
            let spec = &world["objects"]["statefulset/synthetic-app"]["spec"]["template"]["spec"];
            let engine = args.iter().any(|a| a == "engine");
            ok(if broken(world, spec) && !engine {
                format!("{REASON}\n")
            } else {
                String::new()
            })
        }
        "delete" => {
            if args[0] != "pod/synthetic-update-pull" || !args.iter().any(|a| a == "--wait=true") {
                return fail("must wait for the pull pod");
            }
            if world["pull_running"] == true && world["cannot_delete"] == true {
                return fail("cannot delete yet");
            }
            world["pull_running"] = json!(false);
            ok(String::new())
        }
        "create" => {
            world["pull"] = serde_json::from_slice(input).unwrap();
            // A quota on CPU limits, as a namespace has it.
            let asked: u64 = containers(&world["pull"]["spec"], "containers")
                .map(|c| millis(c["resources"]["limits"]["cpu"].as_str().unwrap()))
                .sum();
            if world["cpu_free"].as_u64().is_some_and(|free| asked > free) {
                return fail("forbidden: exceeded quota");
            }
            world["pull_running"] = json!(true);
            if world["abort_pull"] == true {
                world["dead"] = json!(true);
                return fail("lost reply");
            }
            ok(String::new())
        }
        other => fail(&format!("unknown verb {other}")),
    }
}

/// One call of the stand-in script; a no-op in an ordinary test run.
#[test]
fn stand_in() {
    let Ok(dir) = std::env::var("FAKE_CLUSTER") else {
        return;
    };
    let dir = PathBuf::from(dir);
    // Each argument ends with a NUL: one of them is a whole SQL script.
    let args: Vec<String> = fs::read_to_string(dir.join("args"))
        .unwrap()
        .split_terminator('\0')
        .map(str::to_owned)
        .collect();
    let input = fs::read(dir.join("stdin")).unwrap();
    // The API processes one request atomically, even for two independent service volumes.
    let api = fs::File::open(dir.join("world.json")).unwrap();
    api.lock().unwrap();
    let mut world = read_world(&dir);
    let n = world["calls"].as_u64().unwrap() + 1;
    world["calls"] = json!(n);
    let verb = args[0].clone();
    let dry = args.iter().any(|a| a.starts_with("--dry-run"));
    let writes = !dry
        && match verb.as_str() {
            "patch" | "create" | "delete" => true,
            "exec" => args.iter().any(|a| a == "psql" || a == "sh"),
            _ => false,
        };
    world["log"]
        .as_array_mut()
        .unwrap()
        .push(json!({"verb": verb, "writes": writes, "args": args[2..].join(" ")}));
    // A custom-format dump and its restore are binary pipes.
    if verb == "exec" && world["live"] == true && args[2] == "-i" && args[3] == "synthetic-db-0" {
        let cmd = &args[args.iter().position(|v| v == "--").unwrap() + 1..];
        if cmd[0] != "df" {
            let output = postgres_output(&world, cmd, &input).unwrap();
            write_world(&dir, &world);
            if cmd[0] == "pg_dump" && fs::remove_file(dir.join("interrupt")).is_ok() {
                assert!(output.status.success() && output.stdout.starts_with(b"PGDMP"));
                fs::write(dir.join("out"), &output.stdout[..output.stdout.len() / 2]).unwrap();
                fs::write(dir.join("code"), "partial\n").unwrap();
            } else {
                fs::write(dir.join("out"), output.stdout).unwrap();
                fs::write(dir.join("err"), output.stderr).unwrap();
                fs::write(
                    dir.join("code"),
                    format!("{}\n", output.status.code().unwrap_or(1)),
                )
                .unwrap();
            }
            return;
        }
    }
    let (mut code, mut out, mut err) = if world["dead"] == true || world["die_before"] == n {
        if world["die_before"] == n {
            world["dead"] = json!(true);
        }
        (1, String::new(), "gone".to_owned())
    } else if world["hang"] == args[2]
        || world["open_input"] == true && verb == "exec" && args.iter().any(|a| a == "-i")
    {
        // With `open_input`: whoever asks the call to carry an input waits for its end, which never comes.
        world["hang"] = Value::Null;
        write_world(&dir, &world);
        fs::write(dir.join("code"), "hang\n").unwrap();
        return;
    } else {
        let annotation =
            verb == "patch" && args[2] == APP && args[5].contains("/metadata/annotations");
        if writes && !annotation {
            let saved: Value =
                serde_json::from_slice(&fs::read(dir.join("root/updater/state.json")).unwrap())
                    .unwrap();
            if args.iter().any(|arg| arg.contains("CREATE DATABASE")) {
                world["copy_message"] = saved["message"].clone();
            }
            if mark(&world).is_null() || mark(&world) != &saved["cluster_claim"] {
                world["violations"]
                    .as_array_mut()
                    .unwrap()
                    .push(json!(format!("{verb} without own claim")));
            }
        }
        night::reply(&dir, &mut world, &verb, &args[2..], &input)
            .unwrap_or_else(|| answer_call(&mut world, &verb, &args[2..], &input))
    };
    if ["die_before", "die_after", "lose"]
        .iter()
        .any(|key| world[*key] == n)
    {
        world["reached"] = json!(n);
    }
    if world["die_after"] == n {
        world["dead"] = json!(true);
    }
    if world["die_after"] == n || world["lose"] == n {
        (code, out, err) = (1, String::new(), "connection lost".into());
    }
    if world["ends"] == true {
        world["dead"] = json!(true);
    }
    write_world(&dir, &world);
    fs::write(dir.join("out"), out).unwrap();
    fs::write(dir.join("err"), err).unwrap();
    if world["die_before"] == n || world["die_after"] == n {
        code = 97;
    }
    fs::write(dir.join("code"), format!("{code}\n")).unwrap();
}

/// A CPU quantity as Kubernetes writes it, in thousandths.
fn millis(cpu: &str) -> u64 {
    let cpu = cpu.trim_matches('"');
    match cpu.strip_suffix('m') {
        Some(thousandths) => thousandths.parse().unwrap(),
        None => cpu.parse::<u64>().unwrap() * 1000,
    }
}

// The installation and its service.

impl Cluster {
    pub(crate) fn fixture(origin: &str) -> Self {
        Self {
            name: "synthetic".into(),
            namespace: "space".into(),
            origin: origin.into(),
            node: "node".into(),
            pull_secrets: Value::Null,
            busy: Mutex::default(),
        }
    }
}

fn service(dir: &Path) -> Runtime {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let mut runtime = Runtime::open(dir.join("root")).unwrap();
    runtime.programs = format!("{}:/usr/bin:/bin", dir.join("bin").display());
    runtime.tick = Duration::from_millis(1);
    runtime.cluster = Some(Cluster::fixture("https://home.example.net"));
    runtime.adopt().unwrap();
    let updater = read_world(dir)["updater_pod"].as_str().unwrap().to_owned();
    runtime.itself = Some(Itself {
        id: "synthetic-updater-0".into(),
        name: "synthetic-updater".into(),
        image: updater,
        package: None,
    });
    runtime
}

/// A folder with the pretend cluster running `OLD`, the stand-in, and the service's volume.
fn installation(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("lumen-cluster-{name}-{}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    let root = dir.join("root");
    for folder in ["bin", "root/updater", "root/updater-api"] {
        fs::create_dir_all(dir.join(folder)).unwrap();
    }
    let script = format!(
        r#"#!/bin/sh
cd '{dir}' || exit 9
if [ -d night ]; then exec 8>requests; flock 8; fi
printf '%s\0' "$@" > args
cat > stdin
rm -f code
FAKE_CLUSTER='{dir}' '{exe}' --exact cluster::tests::stand_in --test-threads=1 8>&- >harness.log 2>&1
read code < code || exit 9
[ "$code" = hang ] && exec sleep 30
cat out
if [ "$code" = partial ]; then
    touch dumping
    while [ ! -e resume ]; do sleep 0.02; done
    exit 1
fi
cat err >&2
exit "$code"
"#,
        dir = dir.display(),
        exe = std::env::current_exe().unwrap().display(),
    );
    fs::write(dir.join("bin/kubectl"), script).unwrap();
    fs::set_permissions(dir.join("bin/kubectl"), fs::Permissions::from_mode(0o755)).unwrap();
    fs::write(root.join("updater-api/operation.lock"), "").unwrap();
    fs::write(
        root.join(".lumen-install.json"),
        json!({"format": 1, "host_dir": root, "name": "synthetic"}).to_string(),
    )
    .unwrap();
    let config = Config {
        channel: String::new(),
        registry: "example.test/lumen".into(),
        username: None,
        token: None,
        public_key: BASE64_STANDARD.encode(keys().public_key().as_ref()),
    };
    fs::write(
        root.join("updater/config.json"),
        serde_json::to_vec(&config).unwrap(),
    )
    .unwrap();
    write_world(&dir, &pretend(OLD));
    dir
}

/// Looks at the cluster and takes over what it says, as the service does before each request.
async fn look(runtime: &Runtime) -> Option<BTreeSet<String>> {
    let seen = runtime.observe().await;
    drop(runtime.host_lock_synced(seen.as_ref()).unwrap());
    seen
}

async fn take(runtime: &Runtime, release: &Release) {
    give(runtime, release).await.unwrap();
}

#[tokio::test]
async fn taking_over_the_volume_recognizes_the_package_without_an_offer() {
    let dir = installation("package");
    let package = dir.join("package");
    fs::create_dir(&package).unwrap();
    let mut installed = release(1, OLD);
    installed.expires = 1; // An installed version is still identifiable when the offer has expired.
    let text = serde_json::to_vec(&sign(&installed)).unwrap();
    fs::write(package.join("installed-release.json"), &text).unwrap();
    let der = [
        &[48, 42, 48, 5, 6, 3, 43, 101, 112, 3, 33, 0][..],
        keys().public_key().as_ref(),
    ]
    .concat();
    fs::write(package.join("release.pub"), BASE64_STANDARD.encode(der)).unwrap();
    fs::write(
        package.join("update-source.json"),
        r#"{"channel":"","registry":"example.test/lumen"}"#,
    )
    .unwrap();
    let root = dir.join("root");
    let wanted = Wanted {
        cluster: true,
        package: Some(package),
        ..Wanted::default()
    };
    let _lock = claim_volume(&root, wanted).await.unwrap();
    let runtime = service(&dir);
    look(&runtime).await;
    assert_eq!(runtime.status()["current"]["sequence"], 1);
    assert_eq!(fs::read(root.join("installed-release.json")).unwrap(), text);
    fs::remove_dir_all(&dir).unwrap();
}

/// A signed text handed in, as `offer` does it.
async fn give(runtime: &Runtime, release: &Release) -> Result<()> {
    let seen = look(runtime).await;
    let said = runtime.hand_in(sign(release), seen.as_ref());
    look(runtime).await;
    said
}

/// The service knows `OLD` as installed and has `next` booked, loaded and due.
async fn booked(
    name: &str,
    next: [&str; 6],
    arrange: impl FnOnce(&mut Value),
) -> (PathBuf, Runtime) {
    let dir = installation(name);
    let runtime = service(&dir);
    take(&runtime, &release(1, OLD)).await;
    assert_eq!(
        runtime.status()["current"]["sequence"],
        1,
        "{}",
        runtime.status()
    );
    take(&runtime, &release(2, next)).await;
    change_world(&dir, arrange);
    runtime.download().await.unwrap();
    let offer = runtime.status()["offer"].as_str().unwrap().to_owned();
    runtime.schedule(&offer, None).unwrap();
    change_world(&dir, |w| {
        w["calls"] = json!(0);
        w["log"] = json!([]);
    });
    (dir, runtime)
}

/// One round of the service's clock, without what it does after an error.
async fn run(runtime: &Runtime) -> Result<()> {
    look(runtime).await;
    let Some(plan) = runtime.state.lock().unwrap().plan.clone() else {
        return Ok(());
    };
    runtime.run_plan(&plan, Utc::now().timestamp()).await
}

/// One round of the clock with its error handling.
async fn round(runtime: &Runtime) {
    let seen = look(runtime).await;
    let plan = runtime.state.lock().unwrap().plan.clone();
    if let Some(plan) = plan {
        Box::pin(crate::execute_booking(runtime, &plan, seen.is_some())).await;
    }
}

/// Killed, or ended by Kubernetes for the new service.
fn gone(dir: &Path) -> bool {
    let world = read_world(dir);
    world["dead"] == true || world["ends"] == true
}

/// Restart the running pod. Only a ready successor replaces it.
async fn restart(dir: &Path) -> Runtime {
    loop {
        change_world(dir, |w| {
            w["dead"] = json!(null);
            w["ends"] = json!(null);
        });
        let runtime = service(dir);
        if let Err(error) = runtime.recover(true).await {
            let _ = runtime.recovery_failure(&error);
        }
        finish(&runtime).await;
        if !gone(dir) {
            return runtime;
        }
    }
}

/// What `finish` and the clock do until nothing is open.
async fn finish(runtime: &Runtime) {
    for _ in 0..4 {
        if runtime.pending()
            && let Err(error) = runtime.recover(false).await
        {
            let _ = runtime.recovery_failure(&error);
            continue;
        }
        if runtime.state.lock().unwrap().renewal.is_some()
            && let Err(error) = runtime.renew().await
        {
            crate::failure(runtime, error).await;
            continue;
        }
        round(runtime).await;
    }
}

/// The service goes on until nothing is open: as the same process, or as the next one if this one is gone.
async fn carry_on(dir: &Path, runtime: Runtime) -> Runtime {
    if !gone(dir) {
        finish(&runtime).await;
        if !gone(dir) {
            return runtime;
        }
    }
    restart(dir).await
}

/// Lumen is open and whole: one version everywhere, its data migrated by exactly that version. Returns its number.
fn settled(dir: &Path, runtime: &Runtime, context: &str) -> u64 {
    let world = read_world(dir);
    let state = runtime.state.lock().unwrap().clone();
    let context = format!(
        "{context}: phase {} {} / {}",
        state.phase,
        state.message,
        serde_json::to_string(&world["log"]).unwrap()
    );
    assert!(
        state.recovery.is_none()
            && state.renewal.is_none()
            && state.plan.is_none()
            && !runtime.pending(),
        "{context}"
    );
    let current = state.current.expect(&context);
    assert_eq!(world["violations"], json!([]), "{context}");
    assert!(mark(&world).is_null(), "{context}");
    assert_eq!(world["marker"], false, "{context}");
    assert_eq!(
        world["objects"]["service/synthetic-web"]["spec"]["selector"],
        json!({"app": "synthetic-app"}),
        "{context}"
    );
    for set in ["statefulset/synthetic-app", "statefulset/synthetic-db"] {
        assert_eq!(replicas_of(&world, set), 1, "{context}");
    }
    for (object, container, role) in [
        ("statefulset/synthetic-app", "api", "api"),
        ("statefulset/synthetic-app", "worker", "api"),
        ("statefulset/synthetic-app", "web", "web"),
        ("statefulset/synthetic-app", "code-runtime", "code_runtime"),
        ("statefulset/synthetic-app", "rest", "rest"),
        ("statefulset/synthetic-db", "postgres", "db"),
        ("cronjob/synthetic-check", "check", "api"),
    ] {
        assert_eq!(
            digest_in(&world, object, container),
            digest_of(&current.images[role]).unwrap(),
            "{object} {container}: {context}"
        );
    }
    assert_eq!(
        digest_in(&world, "deployment/synthetic-diagnostics", "d"),
        digest_text("a0"),
        "{context}"
    );
    assert_eq!(
        migrated(&world),
        digest_of(&current.images["api"]).unwrap(),
        "{context}"
    );
    current.sequence
}

#[tokio::test]
async fn a_good_version_is_installed_and_only_images_change() {
    let (dir, runtime) = booked("good", NEW, |_| ()).await;
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "install"), 2);
    let status = runtime.status();
    assert_eq!(
        (status["phase"].as_str(), status["manager"].as_str()),
        (Some("complete"), Some("kubernetes"))
    );
    let world = read_world(&dir);
    let log: Vec<&str> = world["log"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|c| c["verb"] == "patch")
        .map(|c| c["args"].as_str().unwrap())
        .collect();
    assert!(
        !log.iter()
            .any(|c| c.contains("statefulset/synthetic-db") && !c.contains("dry-run")),
        "{log:?}"
    );
    assert!(
        world["pull"]["spec"]["containers"]
            .as_array()
            .unwrap()
            .len()
            >= 5
    );
    // The way back with the same data: the previous images, and the copy of before.
    runtime.rollback(1).await.unwrap();
    let back = read_world(&dir);
    assert_eq!(runtime.status()["current"]["sequence"], 1);
    assert_eq!(runtime.status()["phase"], "complete");
    for (container, tag) in [("api", "a1"), ("web", "b1"), ("code-runtime", "c1")] {
        assert_eq!(
            digest_in(&back, "statefulset/synthetic-app", container),
            digest_text(tag)
        );
    }
    assert_eq!(
        world["objects"]["deployment/synthetic-updater"],
        read_world(&dir)["objects"]["deployment/synthetic-updater"]
    );
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_broken_version_is_undone_and_says_why() {
    let (dir, runtime) = booked("broken", NEW, |w| w["broken"] = json!(["a2"])).await;
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "broken"), 1);
    let status = runtime.status();
    assert_eq!(status["phase"], "recovered", "{status}");
    assert_eq!(status["reason"]["en"], "The database is too old.");
    assert_eq!(runtime.state.lock().unwrap().held_sequence, Some(2));
    assert!(
        status["snapshot"].is_null(),
        "the copy is now the live database"
    );
    assert_eq!(
        read_world(&dir)["databases"],
        json!({"lumen": digest_text("a1")}),
        "what filled the disk does not stay"
    );
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_booking_that_needs_help_to_recover_does_not_still_say_running() {
    let (dir, runtime) = booked("lost-copy", NEW, |w| {
        w["broken"] = json!(["a2"]);
        w["lost_copy"] = json!(true);
    })
    .await;
    round(&runtime).await;
    let status = runtime.status();
    assert_eq!(status["phase"], "recovery_failed");
    assert_eq!(status["busy"], false);
    assert!(status["last_plan"].is_object());
    assert_eq!(status["outcome"], "failed");
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_new_database_image_stops_the_database_and_goes_back_with_the_rest() {
    let next = ["a2", "b2", "c2", "d2", "e1", "f1"];
    for (broken, expected) in [(json!([]), 2), (json!(["d2"]), 1)] {
        let (dir, runtime) = booked("database", next, |w| w["broken"] = broken).await;
        round(&runtime).await;
        assert_eq!(settled(&dir, &runtime, "database image"), expected);
        fs::remove_dir_all(dir).unwrap();
    }
}

/// Exercise the full service, including recovery calls and a successor taking over.
async fn drive(dir: PathBuf, runtime: Runtime, stop: u64) -> (Runtime, u64) {
    use crate::runtime::WRITE_BOUNDARY;
    WRITE_BOUNDARY
        .scope(std::cell::Cell::new((0, stop)), async {
            Box::pin(round(&runtime)).await;
            let runtime = Box::pin(carry_on(&dir, runtime)).await;
            (runtime, WRITE_BOUNDARY.with(|v| v.get().0))
        })
        .await
}

async fn calls(name: &str, next: [&str; 6], arrange: fn(&mut Value)) -> (Vec<bool>, u64) {
    let (dir, runtime) = booked(name, next, arrange).await;
    let (runtime, count) = drive(dir.clone(), runtime, 0).await;
    let world = read_world(&dir);
    let expected = if world["broken"].as_array().is_some_and(|l| !l.is_empty()) {
        1
    } else {
        2
    };
    assert_eq!(settled(&dir, &runtime, name), expected);
    if world["broken"] == json!(["f2"]) {
        assert!(world["executions"].is_null());
        assert_eq!(world["renewals"], 1);
    } else {
        assert_eq!(world["executions"], 1);
    }
    fs::remove_dir_all(dir).unwrap();
    (
        world["log"]
            .as_array()
            .unwrap()
            .iter()
            .map(|c| c["writes"] == true)
            .collect(),
        count,
    )
}

/// A cut must actually unwind the service at the named boundary. A lost reply
/// must reach the same call without killing the task. Neither may install twice.
async fn interrupt(dir: &Path, runtime: Runtime, fault: &str, n: u64) {
    let stop = if fault == "local" {
        n
    } else {
        change_world(dir, |w| w[fault] = json!(n));
        0
    };
    let task = tokio::spawn(drive(dir.to_path_buf(), runtime, stop)).await;
    if stop == 0 {
        assert_eq!(read_world(dir)["reached"], n, "{fault} {n}");
    }
    let runtime = if fault == "lose" {
        task.unwrap().0
    } else {
        let panic = task.err().expect("the service never stopped").into_panic();
        if panic.downcast_ref::<u64>() != Some(&stop) {
            std::panic::resume_unwind(panic);
        }
        restart(dir).await
    };
    let result = settled(dir, &runtime, &format!("{fault} {n}"));
    let world = read_world(dir);
    assert_eq!(
        digest_of(world["updater_pod"].as_str().unwrap()).unwrap(),
        digest_in(&world, "deployment/synthetic-updater", "updater"),
        "{fault} {n}"
    );
    assert!(
        world["renewals"].as_u64().unwrap_or_default() <= 1,
        "{fault} {n}"
    );
    let executions = world["executions"].as_u64().unwrap_or(0);
    assert!(
        executions <= 1 && (result != 2 || executions == 1),
        "{fault} {n}: {executions}"
    );
}

/// The process dies before each call and after each call that changed something, and each such answer gets lost once:
/// Lumen always ends up whole, on the old or the new version.
async fn abort_everywhere(name: &'static str, next: [&'static str; 6], arrange: fn(&mut Value)) {
    let (writes, local) = calls(name, next, arrange).await;
    let mut cases: Vec<_> = (1..=local).map(|n| ("local", n)).collect();
    for (n, writes) in writes.iter().enumerate().map(|(n, w)| (n as u64 + 1, *w)) {
        cases.push(("die_before", n));
        if writes {
            cases.extend([("die_after", n), ("lose", n)]);
        }
    }
    let cases = Arc::new(Mutex::new(cases));
    let mut workers = tokio::task::JoinSet::new();
    for worker in 0..8 {
        let cases = cases.clone();
        workers.spawn(async move {
            loop {
                let Some((fault, n)) = cases.lock().unwrap().pop() else {
                    return;
                };
                let (dir, runtime) = booked(&format!("{name}-{worker}"), next, arrange).await;
                interrupt(&dir, runtime, fault, n).await;
                fs::remove_dir_all(dir).unwrap();
            }
        });
    }
    while let Some(done) = workers.join_next().await {
        done.unwrap();
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 8)]
async fn an_abort_anywhere_in_a_good_install_ends_whole() {
    abort_everywhere("abort", NEW, |_| ()).await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 8)]
async fn an_abort_anywhere_in_the_way_back_ends_whole() {
    abort_everywhere("abort-back", NEW, |w| w["broken"] = json!(["a2"])).await;
}

const RENEWS_TOO: [&str; 6] = ["a2", "b2", "c2", "d1", "e1", "f2"];

fn assert_waits_for_backup(runtime: &Runtime) {
    let status = runtime.status();
    assert_eq!(status["phase"], "waiting");
    for language in ["de", "en"] {
        let why = status["reason"][language].as_str().unwrap();
        assert!(
            why.contains("backup-7") && why.contains("2026-12-27T09:30:00Z"),
            "{why}"
        );
    }
}

fn writes(world: &Value) -> usize {
    world["log"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|c| c["writes"] == true)
        .count()
}

#[tokio::test]
async fn two_services_with_separate_volumes_cannot_both_start_a_switch() {
    let broken = |w: &mut Value| w["broken"] = json!(["a2"]);
    let (left, a) = booked("left", NEW, broken).await;
    let (right, mut b) = booked("right", NEW, broken).await;
    b.itself.as_mut().unwrap().name = "other-updater".into();
    fs::remove_file(right.join("world.json")).unwrap();
    fs::hard_link(left.join("world.json"), right.join("world.json")).unwrap();
    // The winner keeps its claim for recovery so that the other cannot simply run later.
    let (first, second) = tokio::join!(run(&a), run(&b));
    assert_ne!(
        first.is_err(),
        second.is_err(),
        "one switch, one waiting booking"
    );
    let (winner, waiting) = if first.is_err() { (&a, &b) } else { (&b, &a) };
    assert!(mark(&read_world(&left)).is_string());
    assert!(winner.pending());
    assert_eq!(waiting.status()["phase"], "waiting");
    assert!(waiting.status()["plan"].is_object());
    assert!(!waiting.pending());
    winner.recover(false).await.unwrap();
    assert_eq!(settled(&left, winner, "race"), 1);
    fs::remove_dir_all(left).unwrap();
    fs::remove_dir_all(right).unwrap();
}

#[tokio::test]
async fn a_foreign_claim_holds_the_booking_even_when_the_app_is_stopped() {
    for (name, next) in [("held", NEW), ("held-renew", RENEWS_TOO)] {
        let (dir, runtime) = booked(name, next, |w| w["renews"] = json!(true)).await;
        change_world(&dir, |w| {
            w["objects"][APP]["metadata"]["annotations"][BUSY] = json!(OTHER);
            w["objects"][APP]["spec"]["replicas"] = json!(0);
        });
        round(&runtime).await;
        assert_waits_for_backup(&runtime);
        let world = read_world(&dir);
        assert_eq!(mark(&world), OTHER);
        assert_eq!(writes(&world), 0);
        assert!(runtime.state.lock().unwrap().renewal.is_none());
        assert!(runtime.status()["plan"].is_object());
        change_world(&dir, |w| {
            w["objects"][APP]["metadata"]["annotations"] = json!({"keep": "yes"});
            w["objects"][APP]["spec"]["replicas"] = json!(1);
        });
        // The clock resumes the booking. A replaced service exits before it can handle any error.
        let _ = run(&runtime).await;
        let runtime = carry_on(&dir, runtime).await;
        assert_eq!(settled(&dir, &runtime, name), 2);
        assert_eq!(
            read_world(&dir)["objects"][APP]["metadata"]["annotations"],
            json!({"keep":"yes"})
        );
        fs::remove_dir_all(dir).unwrap();
    }
}

#[tokio::test]
async fn a_competing_claim_from_the_same_read_wins_alone() {
    let (dir, runtime) = booked("race", NEW, |_| ()).await;
    change_world(&dir, |w| w["race_claim"] = json!(true));
    round(&runtime).await;
    let world = read_world(&dir);
    assert_eq!(mark(&world), OTHER);
    assert_waits_for_backup(&runtime);
    assert_eq!(writes(&world), 1);
    assert_eq!(runtime.status()["current"]["sequence"], 1);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn releasing_a_claim_never_removes_a_new_owner() {
    let (dir, runtime) = booked("release", NEW, |_| ()).await;
    change_world(&dir, |w| w["race_release"] = json!(true));
    round(&runtime).await;
    assert_eq!(mark(&read_world(&dir)), OTHER);
    let runtime = restart(&dir).await;
    assert_eq!(mark(&read_world(&dir)), OTHER);
    assert_eq!(runtime.status()["current"]["sequence"], 2);
    assert!(!runtime.pending());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn retrying_just_the_release_keeps_a_waiting_booking_and_leaves_the_app_alone() {
    let (dir, runtime) = booked("release-later", NEW, |_| ()).await;
    change_world(&dir, |w| {
        w["active"] = json!(1);
        w["cannot_release"] = json!(true);
    });
    round(&runtime).await;
    assert!(runtime.pending());
    assert!(runtime.status()["plan"].is_object());
    assert!(mark(&read_world(&dir)).is_string());
    change_world(&dir, |w| {
        w["cannot_release"] = json!(false);
        w["log"] = json!([]);
    });
    runtime.recover(false).await.unwrap();
    let world = read_world(&dir);
    assert_eq!(writes(&world), 2, "no pull pod, release");
    assert!(mark(&world).is_null());
    assert_eq!(runtime.status()["phase"], "waiting");
    assert!(!runtime.pending());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_restart_recognizes_only_its_own_claim_during_recovery() {
    let (dir, runtime) = booked("restart-owner", NEW, |w| w["broken"] = json!(["a2"])).await;
    run(&runtime).await.unwrap_err();
    drop(runtime);
    let ours = mark(&read_world(&dir)).clone();
    let mut different: Value =
        serde_json::from_str(ours.as_str().expect("claim until recovery")).unwrap();
    different["owner"] = json!("other-updater");
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"][BUSY] = json!(different.to_string());
        w["log"] = json!([]);
    });
    let runtime = restart(&dir).await;
    assert!(runtime.pending());
    let world = read_world(&dir);
    assert_eq!(mark(&world), &different.to_string());
    assert_eq!(writes(&world), 0);
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"][BUSY] = ours
    });
    finish(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "restart"), 1);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_foreign_claim_also_stops_the_pull_pod_and_a_requested_rollback() {
    let (dir, runtime) = booked("other-writes", NEW, |_| ()).await;
    round(&runtime).await;
    take(&runtime, &release(3, ["a3", "b3", "c3", "d1", "e1", "f1"])).await;
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"][BUSY] = json!(OTHER);
        w["log"] = json!([]);
    });
    let busy = "Am Server läuft gerade ein anderer Vorgang. Versuch es danach noch einmal.";
    let runtime = Arc::new(runtime);
    for request in [
        crate::Request::Download,
        crate::Request::Rollback { sequence: 1 },
    ] {
        assert_eq!(
            crate::answer(&runtime, request).await,
            json!({"ok":false, "error":busy})
        );
    }
    assert_eq!(runtime.download().await.unwrap_err().to_string(), busy);
    assert!(runtime.status()["downloaded"].is_null());
    assert_eq!(runtime.rollback(1).await.unwrap_err().to_string(), busy);
    let world = read_world(&dir);
    assert_eq!(mark(&world), OTHER);
    assert_eq!(writes(&world), 0);
    assert_eq!(runtime.status()["current"]["sequence"], 2);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn only_an_open_booking_shows_a_foreign_claim() {
    let (dir, runtime) = booked("cancel-busy", NEW, |_| ()).await;
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"][BUSY] = json!(OTHER)
    });
    round(&runtime).await;
    assert_waits_for_backup(&runtime);
    let plan = runtime.state.lock().unwrap().plan.clone().unwrap();
    runtime.cancel(&plan.id).unwrap();
    assert_eq!(runtime.status()["phase"], "cancelled");
    assert_eq!(runtime.status()["busy"], false);
    assert!(runtime.schedule(&plan.offer, None).is_err());
    runtime
        .schedule(
            runtime.status()["offer"].as_str().unwrap(),
            Some(Utc::now().timestamp() + 600),
        )
        .unwrap();
    assert_eq!(runtime.status()["phase"], "scheduled");
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_rollback_rechecks_the_installed_images_after_taking_the_claim() {
    let (dir, runtime) = booked("rollback-race", NEW, |_| ()).await;
    round(&runtime).await;
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"][BUSY] = json!(OTHER);
        w["finish_elsewhere"] = json!(true);
        w["log"] = json!([]);
    });
    let error = crate::perform(
        &runtime,
        crate::Request::Rollback { sequence: 1 },
        runtime.observe().await,
    )
    .await
    .unwrap_err();
    assert_eq!(error.to_string(), CHANGED);
    let world = read_world(&dir);
    assert_eq!(writes(&world), 3, "claim, no pull pod, release");
    assert!(mark(&world).is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_late_claim_is_recognized_even_after_the_service_forgot_its_state() {
    let dir = installation("late-claim");
    let runtime = service(&dir);
    let late = r#"{"owner":"synthetic-updater","operation":"update","since":"2026-12-27T09:30:00Z","id":"late"}"#;
    runtime.recover(true).await.unwrap();
    // The API accepts the old request only after the restart checked for a claim.
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"][BUSY] = json!(late)
    });
    look(&runtime).await;
    assert_eq!(
        runtime.state.lock().unwrap().cluster_claim.as_deref(),
        Some(late)
    );
    finish(&runtime).await;
    assert!(mark(&read_world(&dir)).is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn opening_survives_an_image_change_until_the_app_is_reachable() {
    let (dir, runtime) = booked("opening", NEW, |_| ()).await;
    runtime
        .change(|s| {
            s.plan = None;
            s.phase = "opening".into()
        })
        .unwrap();
    change_world(&dir, |w| {
        w["objects"][APP]["spec"]["template"]["spec"]["containers"][2]["image"] =
            json!(image("web", "b3"));
        w["marker"] = json!(true);
        w["objects"]["service/synthetic-web"]["spec"]["selector"] =
            json!({"app":"synthetic-updater"});
    });
    look(&runtime).await;
    assert!(runtime.pending());
    runtime.recover(false).await.unwrap();
    let world = read_world(&dir);
    assert_eq!(world["marker"], false);
    assert_eq!(
        world["objects"]["service/synthetic-web"]["spec"]["selector"]["app"],
        "synthetic-app"
    );
    assert!(mark(&world).is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn an_interrupted_download_keeps_its_claim_until_the_pull_pod_is_gone() {
    let dir = installation("aborted-pull");
    let runtime = service(&dir);
    take(&runtime, &release(1, OLD)).await;
    take(&runtime, &release(2, NEW)).await;
    change_world(&dir, |w| {
        w["abort_pull"] = json!(true);
        w["cannot_delete"] = json!(true)
    });
    runtime.download().await.unwrap_err();
    drop(runtime);
    let runtime = restart(&dir).await;
    let world = read_world(&dir);
    assert_eq!(world["pull_running"], true);
    assert!(mark(&world).is_string() && runtime.pending());
    change_world(&dir, |w| w["cannot_delete"] = json!(false));
    finish(&runtime).await;
    let world = read_world(&dir);
    assert_eq!(world["pull_running"], false);
    assert!(mark(&world).is_null());
    assert_eq!(world["violations"], json!([]));
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn the_pull_pod_goes_whatever_the_claim_was_made_for() {
    let dir = installation("pull-under-update");
    let runtime = service(&dir);
    let own = r#"{"owner":"synthetic-updater","operation":"update","since":"2026-12-27T09:30:00Z","id":"late"}"#;
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"][BUSY] = json!(own);
        w["pull_running"] = json!(true);
    });
    look(&runtime).await;
    finish(&runtime).await;
    let world = read_world(&dir);
    assert_eq!(world["pull_running"], false);
    assert!(mark(&world).is_null());
    assert_eq!(world["violations"], json!([]));
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_request_is_answered_before_its_caller_gives_up() {
    let (dir, mut runtime) = booked("slow-answer", NEW, |_| ()).await;
    runtime.minute = Duration::from_secs(8);
    change_world(&dir, |w| w["hang"] = json!("statefulsets,deployments"));
    let started = Instant::now();
    let runtime = Arc::new(runtime);
    let other = crate::Request::Cancel { id: "other".into() };
    let said = crate::answer(&runtime, other).await;
    assert_eq!(said["ok"], false, "{said}");
    assert!(started.elapsed() < Duration::from_secs(4), "{said}");
    // What the caller may already have given up on does not begin either.
    runtime.finish_plan("cancelled").unwrap();
    let phase = runtime.status()["phase"].clone();
    for late in [
        crate::Request::Rollback { sequence: 1 },
        crate::Request::Download,
    ] {
        change_world(&dir, |w| w["hang"] = json!("statefulsets,deployments"));
        let said = crate::answer(&runtime, late).await;
        assert_eq!(said["ok"], false, "{said}");
        assert!(runtime.operation.try_lock().is_ok(), "nothing goes on");
    }
    assert_eq!(runtime.status()["phase"], phase);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn an_error_is_shown_also_when_the_cluster_does_not_answer() {
    let dir = installation("both-fail");
    let runtime = service(&dir);
    take(&runtime, &release(1, OLD)).await;
    change_world(&dir, |w| w["dead"] = json!(true));
    crate::failure(&runtime, anyhow::anyhow!(NOT_LOADED)).await;
    let status = runtime.status();
    assert_eq!(status["phase"], "failed", "{status}");
    assert_eq!(status["message"], NOT_LOADED);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn the_daily_window_uses_the_backup_clock_even_for_quarter_hour_offsets() {
    let (dir, runtime) = booked("daily-zone", NEW, |_| ()).await;
    runtime.finish_plan("cancelled").unwrap();
    let now = Utc::now();
    let start = (now.timestamp() - 900).div_euclid(3600) * 3600 + 900;
    change_world(&dir, |w| w["hour_start"] = json!(start));
    runtime
        .change(|s| {
            s.mode = Mode::Automatic;
            s.zone = Some("Asia/Kathmandu".into());
            s.hour = 3;
        })
        .unwrap();
    let plan = runtime.daily(2, now).await.unwrap().unwrap();
    assert_eq!((plan.start, plan.end), (start, start + 3600));
    let clock = read_world(&dir)["clock"].clone();
    assert_eq!(clock["zone"], "Asia/Kathmandu");
    assert_eq!(clock["hour"], 3);
    assert_eq!(clock["now"], now.timestamp() - 3600);
    assert!(runtime.approved(&plan, start + 3599).unwrap().is_some());
    runtime.cancel(&plan.id).unwrap();
    assert!(runtime.daily(2, now).await.unwrap().is_none());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_timed_booking_waits_for_a_backup_and_keeps_its_deadline() {
    for daily in [false, true] {
        let (dir, runtime) = booked("wait-night", NEW, |_| ()).await;
        runtime.finish_plan("cancelled").unwrap();
        let now = Utc::now();
        if daily {
            runtime
                .change(|s| {
                    s.mode = Mode::Automatic;
                    s.hour = chrono::Timelike::hour(&now) as u8;
                })
                .unwrap();
            runtime.daily(2, now).await.unwrap().unwrap();
        } else {
            let pin = runtime.status()["offer"].as_str().unwrap().to_owned();
            runtime.schedule(&pin, Some(now.timestamp() + 60)).unwrap();
            // The clock has reached the booking, also after a restart.
            runtime
                .change(|s| {
                    let p = s.plan.as_mut().unwrap();
                    p.start -= 60;
                    p.end -= 60;
                })
                .unwrap();
        }
        let runtime = service(&dir);
        let plan = runtime.state.lock().unwrap().plan.clone().unwrap();
        let (done, wait) = tokio::sync::oneshot::channel::<()>();
        runtime.backups.lock().await.insert(
            dir.join("night"),
            tokio::spawn(async move {
                wait.await.unwrap();
            }),
        );
        crate::execute_booking(&runtime, &plan, true).await;
        assert!(!done.is_closed(), "a timed update cancelled the backup");
        assert_eq!(runtime.status()["phase"], "waiting");
        assert!(
            runtime.status()["reason"]["de"]
                .as_str()
                .unwrap()
                .contains("Serversicherung")
        );
        assert_eq!(runtime.status()["plan"]["end"], plan.end);
        if daily {
            runtime.run_plan(&plan, plan.end).await.unwrap();
            assert_eq!(runtime.status()["outcome"], "missed");
            assert!(runtime.status()["plan"].is_null());
            assert!(!done.is_closed());
        }
        done.send(()).unwrap();
        tokio::task::yield_now().await;
        if !daily {
            crate::execute_booking(&runtime, &plan, true).await;
            assert_eq!(runtime.status()["current"]["sequence"], 2);
            assert!(runtime.status()["reason"].is_null());
        }
        fs::remove_dir_all(dir).unwrap();
    }
}

#[tokio::test]
async fn priority_after_a_missed_hour_still_checks_the_release_channel() {
    let (dir, mut rt) = booked("check-first", NEW, |w| w["active"] = json!(1)).await;
    rt.finish_plan("missed").unwrap();
    rt.config.channel = "invalid-url".into();
    rt.change(|s| {
        s.checked_at = None;
        s.mode = Mode::Automatic;
        s.automatic_plan = true;
        s.hour = chrono::Timelike::hour(&Utc::now()) as u8;
    })
    .unwrap();
    let rt = Arc::new(rt);
    let timer = tokio::spawn(crate::scheduled(rt.clone()));
    tokio::time::timeout(Duration::from_secs(10), async {
        loop {
            let state = rt.state.lock().unwrap().clone();
            if state.plan.is_some() || state.phase == "failed" {
                break;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .unwrap();
    timer.abort();
    let _ = timer.await;
    assert!(
        rt.state.lock().unwrap().plan.is_none(),
        "booked before the due channel check"
    );
    assert_eq!(rt.status()["phase"], "failed");
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn the_automatic_hour_books_also_while_someone_else_works() {
    let (dir, runtime) = booked("automatic-busy", NEW, |w| {
        w["objects"][APP]["metadata"]["annotations"] = json!({})
    })
    .await;
    runtime.finish_plan("cancelled").unwrap();
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"][BUSY] = json!(OTHER)
    });
    let hour = chrono::Timelike::hour(&Utc::now()) as u8;
    runtime
        .change(|s| (s.mode, s.hour) = (Mode::Automatic, hour))
        .unwrap();
    let runtime = Arc::new(runtime);
    let clock = tokio::spawn(crate::scheduled(runtime.clone()));
    for _ in 0..200 {
        if runtime.state.lock().unwrap().plan.is_some() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    clock.abort();
    round(&runtime).await;
    assert_waits_for_backup(&runtime);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_renewal_that_could_not_read_its_deployment_has_not_begun() {
    let (dir, runtime) = booked("renewal-unread", RENEWS_TOO, |_| ()).await;
    change_world(&dir, |w| {
        w["objects"]
            .as_object_mut()
            .unwrap()
            .remove("deployment/synthetic-updater");
    });
    round(&runtime).await;
    let state = runtime.state.lock().unwrap().clone();
    assert_eq!((state.phase.as_str(), state.renewal), ("failed", None));
    assert!(state.plan.is_none() && !runtime.pending());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn the_service_renews_itself_before_the_switch_and_the_new_one_carries_it_out() {
    let (dir, runtime) = booked("renew", RENEWS_TOO, |w| w["renews"] = json!(true)).await;
    let _ = run(&runtime).await;
    let world = read_world(&dir);
    assert_eq!(
        digest_in(&world, "deployment/synthetic-updater", "updater"),
        digest_text("f2")
    );
    assert_eq!(
        digest_in(&world, "statefulset/synthetic-app", "api"),
        digest_text("a1"),
        "not switched yet"
    );
    assert_eq!(world["marker"], false, "Lumen stays open");
    let held: Value =
        serde_json::from_str(mark(&world).as_str().expect("claim until takeover")).unwrap();
    assert_eq!(held["owner"], "synthetic-updater");
    assert_eq!(held["operation"], "renewal");
    assert!(chrono::DateTime::parse_from_rfc3339(held["since"].as_str().unwrap()).is_ok());
    assert!(!held["id"].as_str().unwrap().is_empty());
    let runtime = restart(&dir).await;
    assert_eq!(settled(&dir, &runtime, "renewed"), 2);
    assert_eq!(
        runtime.itself.as_ref().unwrap().image,
        release(2, RENEWS_TOO).images["updater"]
    );
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_new_service_that_does_not_start_leaves_the_old_one_and_lumen_open() {
    let (dir, runtime) = booked("renew-fail", RENEWS_TOO, |w| w["broken"] = json!(["f2"])).await;
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "renewal failed"), 1);
    let written = runtime.written.lock().unwrap();
    let begun = written.iter().position(|s| s.renewal.is_some()).unwrap();
    assert!(
        !written[begun..]
            .iter()
            .any(|s| s.renewal.is_none() && s.plan.is_some())
    );
    drop(written);
    assert_eq!(
        digest_in(&read_world(&dir), "deployment/synthetic-updater", "updater"),
        digest_text("f1")
    );
    let status = runtime.status();
    assert_eq!(
        (status["phase"].as_str(), status["message"].as_str()),
        (Some("failed"), Some(RENEW_FAILED))
    );
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test(flavor = "multi_thread", worker_threads = 8)]
async fn an_abort_anywhere_in_a_renewal_ends_whole() {
    abort_everywhere("abort-renew", RENEWS_TOO, |w| w["renews"] = json!(true)).await;
    abort_everywhere("abort-undo", RENEWS_TOO, |w| w["broken"] = json!(["f2"])).await;
}

#[tokio::test]
async fn a_call_that_hangs_ends_and_is_taken_again() {
    let (dir, mut runtime) = booked("hang", NEW, |_| ()).await;
    runtime.minute = Duration::from_millis(200);
    // Hang on the read of the workloads during preparation, independently of earlier calls.
    change_world(&dir, |w| {
        w["hang"] = json!("statefulsets,deployments,cronjobs")
    });
    let started = Instant::now();
    round(&runtime).await;
    assert!(
        started.elapsed() >= Duration::from_secs(3),
        "the call was waited for"
    );
    assert!(
        read_world(&dir)["log"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|call| call["verb"] == "get"
                && call["args"] == "statefulsets,deployments,cronjobs -o json")
            .count()
            >= 2
    );
    assert_eq!(settled(&dir, &runtime, "hang"), 2);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_manual_booking_and_its_policy_are_one_durable_change() {
    let (dir, runtime) = booked("one-write", NEW, |_| ()).await;
    runtime.finish_plan("cancelled").unwrap();
    runtime.change(|s| s.mode = Mode::Automatic).unwrap();
    let offer = runtime.status()["offer"].as_str().unwrap().to_owned();
    let later = Some(Utc::now().timestamp() + 600);
    let temporary = runtime.home.join("state.new");
    fs::create_dir(&temporary).unwrap();
    assert!(runtime.schedule(&offer, later).is_err());
    let refused = service(&dir).status();
    assert!(refused["plan"].is_null());
    assert_eq!(refused["mode"], "automatic");
    fs::remove_dir(temporary).unwrap();

    let writes = || runtime.written.lock().unwrap().len();
    let before = writes();
    runtime.schedule(&offer, later).unwrap();
    assert_eq!(writes() - before, 1);
    let saved = service(&dir).status();
    assert_eq!(saved["plan"]["start"].as_i64(), later);
    assert_eq!(saved["mode"], "download");
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_failed_automatic_preflight_holds_the_version_across_restarts() {
    let (dir, runtime) = booked("hold-before-copy", NEW, |w| w["free"] = json!(0)).await;
    runtime.finish_plan("cancelled").unwrap();
    runtime.change(|s| s.mode = Mode::Automatic).unwrap();
    runtime.install(2).await.unwrap();
    round(&runtime).await;
    assert_eq!(runtime.status()["message"], NO_SPACE);
    let runtime = service(&dir);
    let status = runtime.status();
    assert_eq!(status["held_sequence"], 2);
    assert_eq!(status["held_by_choice"], false);
    assert_eq!(status["mode"], "automatic");
    change_world(&dir, |w| w["free"] = json!(5_000_000));
    runtime
        .schedule(status["offer"].as_str().unwrap(), None)
        .unwrap();
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "manual retry"), 2);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_disk_that_fills_during_the_copy_also_holds_the_automatic_update() {
    let (dir, runtime) = booked("full-at-copy", NEW, |w| w["full_at_copy"] = json!(true)).await;
    runtime.finish_plan("cancelled").unwrap();
    runtime.change(|s| s.mode = Mode::Automatic).unwrap();
    runtime.install(2).await.unwrap();
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "copy refused"), 1);
    assert_eq!(runtime.status()["outcome"], "recovered");
    assert_eq!(service(&dir).status()["held_sequence"], 2);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn the_preflight_retires_the_previous_copy_even_when_there_is_no_room() {
    let (dir, runtime) = booked("old-copy", NEW, |_| ()).await;
    round(&runtime).await;
    let name = runtime.status()["snapshot"].as_str().unwrap().to_owned();
    assert!(read_world(&dir)["databases"][&name].is_string());
    change_world(&dir, |w| w["free"] = json!(0));
    assert_eq!(runtime.rollback(1).await.unwrap_err().to_string(), NO_SPACE);
    assert!(read_world(&dir)["databases"][&name].is_null());
    assert!(service(&dir).status()["snapshot"].is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn the_cluster_describes_the_database_copy_while_it_is_made() {
    let (dir, runtime) = booked("copy-message", NEW, |_| ()).await;
    round(&runtime).await;
    assert_eq!(
        read_world(&dir)["copy_message"],
        "Lumen kopiert die Datenbank auf demselben Datenbankserver. Dateien werden nicht mitgesichert."
    );
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_backup_in_progress_and_a_full_disk_keep_lumen_open() {
    let (dir, runtime) = booked("wait", NEW, |w| w["pg_dump"] = json!(true)).await;
    round(&runtime).await;
    assert!(mark(&read_world(&dir)).is_null());
    let status = runtime.status();
    assert_eq!(
        (status["phase"].as_str(), status["reason"]["en"].as_str()),
        (Some("waiting"), Some(DUMP.1))
    );
    change_world(&dir, |w| {
        w["pg_dump"] = json!(false);
        w["free"] = json!(1000);
    });
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "disk full"), 1);
    assert_eq!(runtime.status()["message"], NO_SPACE);
    assert!(
        !read_world(&dir)["log"].to_string().contains("replicas"),
        "nothing was stopped"
    );
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_new_service_learns_what_is_installed_from_its_signed_text_and_a_change_by_hand_ends_that()
 {
    let dir = installation("setup");
    let runtime = service(&dir);
    look(&runtime).await;
    runtime.hand_in(sign(&release(2, NEW)), None).unwrap();
    look(&runtime).await;
    let status = runtime.status();
    assert_eq!(status["withheld"], 2, "{status}");
    assert_eq!(status["message"], UNKNOWN_CLUSTER);
    // The other way round, as the guide says: first the installed version.
    let dir2 = installation("setup-first");
    let runtime = service(&dir2);
    take(&runtime, &release(1, OLD)).await;
    let before = read_world(&dir2)["objects"].clone();
    assert_eq!(runtime.status()["current"]["sequence"], 1);
    assert_eq!(
        before,
        read_world(&dir2)["objects"],
        "nothing was changed for it"
    );
    // Helm, or a person, puts another image in.
    change_world(&dir2, |w| {
        w["objects"]["statefulset/synthetic-app"]["spec"]["template"]["spec"]["containers"][2]["image"] =
            json!(image("web", "b9"));
    });
    look(&runtime).await;
    assert!(runtime.status()["current"].is_null());
    assert_eq!(runtime.state.lock().unwrap().phase, "manual_change");
    fs::remove_dir_all(dir).unwrap();
    fs::remove_dir_all(dir2).unwrap();
}

/// A version that names the Proton services, mail at `mail`.
fn with_proton(sequence: u64, tags: [&str; 6], mail: &str) -> Release {
    use crate::bridge_versions::{Bridges, Component};
    let part = || Component {
        version: "1".into(),
        storage: 1,
        protocol: 1,
    };
    let mut release = release(sequence, tags);
    release
        .images
        .insert("proton_mail".into(), image("mail", mail));
    release
        .images
        .insert("proton_dav".into(), image("dav", "aa"));
    release.bridges = Some(Bridges {
        proton_mail: part(),
        proton_dav: part(),
    });
    release
}

/// The Proton services of one person as the release tool sets them up: a set each, marked with its role. Mail runs
/// `bb`, the other `aa`.
fn proton_services(world: &mut Value) {
    for (role, part, tag) in [("proton_mail", "mail", "bb"), ("proton_dav", "dav", "aa")] {
        let (name, mut object) = workload(
            "StatefulSet",
            &format!("lumen-bridge-{part}"),
            1,
            json!({"containers": [{"name": "bridge", "image": image(part, tag)}]}),
        );
        object["metadata"]["labels"] = json!({"org.lumen.bridge": role});
        world["objects"][name] = object;
    }
}

#[tokio::test]
async fn an_image_of_a_running_proton_service_is_never_swapped() {
    // What the installed version names for mail, what the next one names, whether services run, whether it goes.
    for (name, from, to, services, goes) in [
        ("proton-same", Some("bb"), "bb", true, true),
        ("proton-new", Some("bb"), "bc", true, false),
        // The first version that names them names what runs.
        ("proton-first", None, "bb", true, true),
        ("proton-first-other", None, "bc", true, false),
        ("proton-none", None, "bc", false, true),
        ("proton-new-none", Some("bb"), "bc", false, true),
    ] {
        let dir = installation(name);
        if services {
            change_world(&dir, proton_services);
        }
        let runtime = service(&dir);
        let installed = match from {
            Some(mail) => with_proton(1, OLD, mail),
            None => release(1, OLD),
        };
        take(&runtime, &installed).await;
        take(&runtime, &with_proton(2, NEW, to)).await;
        match runtime.download().await {
            Ok(()) => assert!(goes, "{name}"),
            Err(error) => {
                assert!(!goes, "{name}: {error:#}");
                assert_eq!(error.downcast_ref::<&str>(), Some(&PROTON), "{name}");
            }
        }
        fs::remove_dir_all(dir).unwrap();
    }
}

#[tokio::test]
async fn the_way_back_to_a_version_without_proton_needs_a_server_without_it() {
    for (name, services) in [("back-without", false), ("back-with", true)] {
        let dir = installation(name);
        if services {
            change_world(&dir, proton_services);
        }
        let runtime = service(&dir);
        take(&runtime, &release(1, OLD)).await;
        take(&runtime, &with_proton(2, NEW, "bb")).await;
        runtime.download().await.unwrap();
        // Said before the click: whether there is a way back afterwards.
        assert_eq!(runtime.status()["returnable"], !services, "{name}");
        runtime.install(2).await.unwrap();
        round(&runtime).await;
        assert_eq!(settled(&dir, &runtime, name), 2);
        assert_eq!(runtime.status()["rollback"], !services, "{name}");
        if services {
            // Asked for all the same, it is refused.
            look(&runtime).await;
            assert!(runtime.rollback(1).await.is_err());
            assert_eq!(runtime.status()["current"]["sequence"], 2);
        }
        if !services {
            runtime.rollback(1).await.unwrap();
            assert_eq!(runtime.status()["current"]["sequence"], 1);
            // And the update after it goes too.
            let third = ["a3", "b3", "c3", "d1", "e1", "f1"];
            take(&runtime, &with_proton(3, third, "bc")).await;
            runtime.download().await.unwrap();
            runtime.install(3).await.unwrap();
            round(&runtime).await;
            // Not `settled`: the data keeps what version 2 migrated, which its stand-in counts as a fault here.
            assert_eq!(runtime.status()["current"]["sequence"], 3);
            assert_eq!(runtime.status()["phase"], "complete");
            // From a version that names Proton to one with another image of it.
            let fourth = ["a4", "b4", "c4", "d1", "e1", "f1"];
            take(&runtime, &with_proton(4, fourth, "bd")).await;
            runtime.download().await.unwrap();
            runtime.install(4).await.unwrap();
            round(&runtime).await;
            assert_eq!(runtime.status()["current"]["sequence"], 4);
        }
        fs::remove_dir_all(dir).unwrap();
    }
}

#[tokio::test]
async fn the_way_back_leaves_a_newer_proton_service_as_it_is() {
    let dir = installation("back-newer");
    change_world(&dir, proton_services);
    let runtime = service(&dir);
    take(&runtime, &with_proton(1, OLD, "bb")).await;
    take(&runtime, &with_proton(2, NEW, "bc")).await;
    let mail = "statefulset/lumen-bridge-mail";
    // Who looks after the server swaps the service by hand; then the version installs like any other.
    change_world(&dir, |w| {
        w["objects"][mail]["spec"]["template"]["spec"]["containers"][0]["image"] =
            json!(image("mail", "bc"));
    });
    runtime.download().await.unwrap();
    runtime.install(2).await.unwrap();
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "back-newer"), 2);
    let swapped = read_world(&dir)["objects"][mail].clone();
    assert_eq!(runtime.status()["rollback"], true);
    look(&runtime).await;
    runtime.rollback(1).await.unwrap();
    assert_eq!(runtime.status()["current"]["sequence"], 1);
    assert_eq!(read_world(&dir)["objects"][mail], swapped);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_new_update_service_judges_the_proton_images_its_version_brings() {
    let dir = installation("renew-proton");
    change_world(&dir, proton_services);
    let runtime = service(&dir);
    take(&runtime, &with_proton(1, OLD, "bb")).await;
    take(&runtime, &with_proton(2, RENEWS_TOO, "bc")).await;
    change_world(&dir, |w| w["renews"] = json!(true));
    // The installed service cannot swap that image; a later one may, so it takes over first.
    runtime.download().await.unwrap();
    runtime.install(2).await.unwrap();
    let _ = run(&runtime).await;
    assert_eq!(
        digest_in(&read_world(&dir), "deployment/synthetic-updater", "updater"),
        digest_text("f2")
    );
    // This one cannot either; it says so with Lumen open.
    let runtime = restart(&dir).await;
    assert_eq!(settled(&dir, &runtime, "renew-proton"), 1);
    assert_eq!(runtime.status()["message"], PROTON);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn without_proton_services_their_data_format_holds_no_update_back() {
    for (name, services) in [("format-none", false), ("format-services", true)] {
        let dir = installation(name);
        if services {
            change_world(&dir, proton_services);
        }
        let runtime = service(&dir);
        take(&runtime, &with_proton(1, OLD, "bb")).await;
        let mut next = with_proton(2, NEW, "bb");
        next.bridges.as_mut().unwrap().proton_mail.storage = 2;
        take(&runtime, &next).await;
        assert_eq!(runtime.download().await.is_ok(), !services, "{name}");
        assert_eq!(runtime.status()["bridge_blocked"], services, "{name}");
        fs::remove_dir_all(dir).unwrap();
    }
}

#[tokio::test]
async fn a_failed_version_leaves_the_pod_templates_exactly_as_they_were() {
    let next = ["a2", "b2", "c2", "d2", "e1", "f1"];
    // Beside the images, the switch changes an annotation and a variable: what a later version may bring along.
    let (dir, runtime) = booked("templates", next, |w| {
        w["broken"] = json!(["a2"]);
        w["adds"] = json!(true);
    })
    .await;
    let before = read_world(&dir)["objects"].clone();
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "templates"), 1);
    let mut after = read_world(&dir)["objects"].clone();
    // The API assigns a new version even when the template goes back byte for byte.
    after[APP]["metadata"]["resourceVersion"] = before[APP]["metadata"]["resourceVersion"].clone();
    for object in [
        "statefulset/synthetic-app",
        "statefulset/synthetic-db",
        "cronjob/synthetic-check",
    ] {
        assert_eq!(after[object], before[object], "{object}");
    }
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn an_image_that_cannot_be_loaded_is_reported_before_anything_is_closed() {
    let dir = installation("pull");
    let runtime = service(&dir);
    take(&runtime, &release(1, OLD)).await;
    take(&runtime, &release(2, NEW)).await;
    change_world(&dir, |w| {
        w["broken"] = json!(["b2"]);
        w["unpullable"] = json!(true);
    });
    let mut runtime = runtime;
    runtime.minute = Duration::from_millis(300);
    let error = runtime.download().await.unwrap_err();
    assert_eq!(error.downcast_ref::<&str>(), Some(&NOT_LOADED));
    assert_eq!(runtime.status()["downloaded"], Value::Null);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn the_automatic_choice_stays_on_when_the_service_books_for_itself() {
    let (dir, runtime) = booked("automatic", NEW, |_| ()).await;
    runtime.finish_plan("cancelled").unwrap();
    runtime.change(|s| s.mode = Mode::Automatic).unwrap();
    runtime.install(2).await.unwrap();
    assert_eq!(runtime.state.lock().unwrap().mode, Mode::Automatic);
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "automatic"), 2);
    fs::remove_dir_all(dir).unwrap();
}

/// The database steps of a whole switch and its way back against a real Postgres, also with the process gone after
/// each step. `LUMEN_TEST_POSTGRES` names a running container with user and database `lumen`; without it nothing runs.
#[tokio::test]
async fn the_database_steps_against_a_real_postgres() {
    let _db = night::DATABASE.lock().await;
    let Ok(container) = std::env::var("LUMEN_TEST_POSTGRES") else {
        return;
    };
    let world = json!({"postgres": container});
    let fresh = || {
        query(
            &world,
            &format!(
                "DROP TABLE IF EXISTS migrated; CREATE TABLE migrated (by text); INSERT INTO migrated VALUES ('{}')",
                digest_text("a1")
            ),
        )
        .unwrap();
    };
    for (broken, expected) in [(json!([]), 2), (json!(["a2"]), 1)] {
        let arrange = |w: &mut Value| {
            w["postgres"] = json!(container);
            w["broken"] = broken.clone();
        };
        // A whole run first: it says which calls are the database steps.
        fresh();
        let (dir, runtime) = booked("postgres", NEW, arrange).await;
        round(&runtime).await;
        assert_eq!(settled(&dir, &runtime, "postgres"), expected);
        let steps: Vec<usize> = read_world(&dir)["log"]
            .as_array()
            .unwrap()
            .iter()
            .enumerate()
            .filter(|(_, c)| c["writes"] == true && c["args"].as_str().unwrap().contains("psql"))
            .map(|(at, _)| at + 1)
            .collect();
        // Look, copy; and on the way back rename and drop the data of the failed version.
        assert_eq!(steps.len(), if expected == 2 { 2 } else { 4 }, "{steps:?}");
        fs::remove_dir_all(dir).unwrap();
        for n in steps {
            for fault in ["die_after", "lose"] {
                fresh();
                let (dir, runtime) = booked("postgres", NEW, arrange).await;
                interrupt(&dir, runtime, fault, n as u64).await;
                fs::remove_dir_all(dir).unwrap();
            }
        }
    }
}

/// A torn connection can leave the input of a call open for ever. A database step that waits for it holds its lock.
#[tokio::test]
async fn a_database_step_waits_for_no_input() {
    let (dir, mut runtime) = booked("open-input", NEW, |w| w["open_input"] = json!(true)).await;
    runtime.minute = Duration::from_millis(200);
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "open input"), 2);
    fs::remove_dir_all(dir).unwrap();
}

const DUMP_RUNS: &str = "Eine Sicherung der Datenbank läuft noch.";

#[tokio::test]
async fn a_restart_before_the_copy_is_confirmed_reopens_with_the_same_booking() {
    let (dir, runtime) = booked("restart-before-copy", NEW, |w| {
        w["in_use"] = json!(1);
        w["interrupt_after_refusal"] = json!(true);
    })
    .await;
    let plan = runtime.status()["plan"].clone();
    let today = Utc::now().format("%Y-%m-%d").to_string();
    runtime
        .change(|s| {
            s.mode = Mode::Automatic;
            s.attempted_day = today.clone();
        })
        .unwrap();
    assert!(run(&runtime).await.is_err());
    assert!(gone(&dir));
    drop(runtime);
    let runtime = service(&dir);
    // At startup the cluster is still unavailable. The next attempt is in the same process.
    let error = runtime.recover(true).await.unwrap_err();
    runtime.recovery_failure(&error).unwrap();
    change_world(&dir, |w| w["dead"] = json!(false));
    runtime.recover(false).await.unwrap();
    let status = runtime.status();
    assert_eq!(status["plan"], plan);
    assert_eq!(status["phase"], "waiting");
    assert_eq!(status["reason"]["wait"], true);
    assert_eq!(
        status["reason"]["de"],
        "Der Update-Dienst wurde neu gestartet."
    );
    assert_ne!(status["outcome"], "started");
    runtime.cancel(plan["id"].as_str().unwrap()).unwrap();
    assert_eq!(service(&dir).state.lock().unwrap().attempted_day, today);
    assert_eq!(read_world(&dir)["marker"], false);
    assert_eq!(replicas_of(&read_world(&dir), APP), 1);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn an_interrupted_reopening_keeps_the_booking_and_why_it_waits() {
    let (dir, runtime) = booked("wait-reopen", NEW, |w| {
        w["in_use"] = json!(3);
        w["interrupt_after_refusal"] = json!(true);
    })
    .await;
    let plan = runtime.status()["plan"].clone();
    round(&runtime).await;
    assert!(gone(&dir));
    assert_eq!(replicas_of(&read_world(&dir), APP), 0);
    drop(runtime);
    let runtime = service(&dir);
    let waiting = || {
        let status = runtime.status();
        assert_eq!(status["plan"], plan);
        assert_eq!(status["reason"]["en"], DUMP.1);
        assert!(status["last_plan"].is_null());
        assert_ne!(status["outcome"], "started");
    };
    waiting();
    change_world(&dir, |w| w["dead"] = json!(false));
    runtime.recover(true).await.unwrap();
    assert_eq!(read_world(&dir)["marker"], false);
    assert_eq!(runtime.status()["phase"], "waiting");
    waiting();
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "after reopening"), 2);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_backup_that_begins_before_the_copy_makes_the_update_wait() {
    // Gone by the next try: nobody notices.
    let (dir, runtime) = booked("in-use-once", NEW, |w| w["in_use"] = json!(1)).await;
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "in use once"), 2);
    fs::remove_dir_all(dir).unwrap();
    // Still there: Lumen opens again as it was, the booking stays and says why.
    let (dir, runtime) = booked("in-use", NEW, |w| w["in_use"] = json!(3)).await;
    round(&runtime).await;
    let status = runtime.status();
    assert_eq!(
        (status["phase"].as_str(), status["reason"]["de"].as_str()),
        (Some("waiting"), Some(DUMP_RUNS)),
        "{status}"
    );
    assert_eq!(status["current"]["sequence"], 1);
    assert!(!status["plan"].is_null());
    assert_eq!(read_world(&dir)["marker"], false);
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "in use, later"), 2);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn learning_a_newer_installed_version_retires_the_older_download() {
    let dir = installation("late-current");
    let runtime = service(&dir);
    take(&runtime, &release(2, NEW)).await;
    assert_eq!(runtime.status()["withheld"], 2);
    runtime.download().await.unwrap();
    assert_eq!(runtime.status()["downloaded"], 2);
    let mut installed = release(3, OLD);
    installed.expires = 1;
    take(&runtime, &installed).await;
    let restarted = service(&dir);
    assert!(restarted.state.lock().unwrap().candidate.is_none());
    assert!(restarted.state.lock().unwrap().downloaded.is_none());
    let status = restarted.status();
    assert_eq!(status["current"]["sequence"], 3);
    assert!(status["candidate"].is_null());
    assert!(status["candidate_sha256"].is_null());
    assert!(status["downloaded"].is_null());
    assert!(status["offer"].is_null());
    assert!(give(&runtime, &release(2, NEW)).await.is_err());
    take(&runtime, &release(4, NEW)).await;
    assert_eq!(runtime.status()["candidate"]["sequence"], 4);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_stale_download_cannot_be_booked_or_installed_as_an_update() {
    let dir = installation("stale-download");
    let runtime = service(&dir);
    take(&runtime, &release(3, OLD)).await;
    runtime
        .change(|s| {
            s.candidate = Some(sign(&release(2, NEW)));
            s.downloaded = Some(2);
        })
        .unwrap();
    assert!(runtime.status()["offer"].is_null());
    assert!(runtime.status()["candidate"].is_null());
    assert!(runtime.status()["downloaded"].is_null());
    assert!(runtime.download().await.is_err());
    assert!(runtime.install(2).await.is_err());
    assert!(runtime.status()["plan"].is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn the_installed_text_is_taken_after_a_newer_one_was_seen_and_after_it_expired() {
    for (name, expires) in [("late", Utc::now().timestamp() + 80_000), ("expired", 1)] {
        let dir = installation(name);
        let runtime = service(&dir);
        // What the channel names first.
        take(&runtime, &release(2, NEW)).await;
        let mut installed = release(1, OLD);
        installed.expires = expires;
        give(&runtime, &installed).await.unwrap();
        let status = runtime.status();
        assert_eq!(status["current"]["sequence"], 1, "{status}");
        assert_eq!(status["candidate"]["sequence"], 2, "{status}");
        assert_eq!(
            status["current_sha256"],
            crate::model::text_sum(&sign(&installed)).unwrap()
        );
        // Any other older text stays refused.
        let mut other = release(1, ["a9", "b1", "c1", "d1", "e1", "f1"]);
        other.expires = expires;
        assert!(give(&runtime, &other).await.is_err());
        fs::remove_dir_all(dir).unwrap();
    }
}

#[tokio::test]
async fn an_update_fits_into_a_tight_quota() {
    // What the test server had left of its CPU limits.
    const ROOM: u64 = 1350;
    let chart = std::fs::read_to_string(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../deploy/charts/lumen-server/templates/updater.yaml"
    ))
    .unwrap();
    let limit = chart.split("limits: {cpu: ").nth(1).unwrap();
    let own = millis(limit.split(',').next().unwrap());
    // While it renews itself, this service is there twice.
    assert!(2 * own <= ROOM, "{own}");
    // And beside it the pod that loads the images, of a release with every role there is.
    let dir = installation("quota");
    let runtime = service(&dir);
    take(&runtime, &with_proton(1, OLD, "aa")).await;
    take(&runtime, &with_proton(2, NEW, "aa")).await;
    change_world(&dir, |w| w["cpu_free"] = json!(ROOM - own));
    runtime.download().await.unwrap();
    fs::remove_dir_all(dir).unwrap();
}

const REFUSED_SAID: &str = "Der Server hat das Vorladen der neuen Version abgelehnt, oft wegen eines Kontingents oder zu wenig Speicher. Wer den Server betreut, findet den Grund im Protokoll des Update-Dienstes.";

#[tokio::test]
async fn a_pod_the_server_or_the_node_turns_away_ends_the_loading_at_once() {
    for (name, key, value) in [
        ("refused", "cpu_free", json!(1)),
        ("evicted", "evicted", json!(true)),
    ] {
        let dir = installation(name);
        let mut runtime = service(&dir);
        take(&runtime, &release(1, OLD)).await;
        take(&runtime, &release(2, NEW)).await;
        change_world(&dir, |w| w[key] = value);
        runtime.minute = Duration::from_millis(20);
        let error = runtime.download().await.unwrap_err();
        assert!(mark(&read_world(&dir)).is_null());
        assert_eq!(read_world(&dir)["violations"], json!([]));
        assert_eq!(
            error.downcast_ref::<&str>(),
            Some(&REFUSED_SAID),
            "{name}: {error:#}"
        );
        fs::remove_dir_all(dir).unwrap();
    }
}

#[tokio::test]
async fn a_way_back_that_has_to_wait_does_not_say_it_happened() {
    let tasks = "Es läuft noch etwas. Versuch es danach noch einmal.";
    for (key, value, why) in [
        ("pg_dump", json!(true), DUMP_RUNS),
        ("active", json!(1), tasks),
        ("in_use", json!(3), DUMP_RUNS),
    ] {
        let (dir, runtime) = booked(&format!("back-{key}"), NEW, |_| ()).await;
        round(&runtime).await;
        change_world(&dir, |w| {
            w[key] = value;
            w["marks"] = json!(0);
        });
        let said = runtime.rollback(1).await;
        let error = said.expect_err(&format!("{key}: {}", runtime.status()));
        assert_eq!(error.downcast_ref::<&str>(), Some(&why), "{error:#}");
        // What the service does with it: said on the page, Lumen open, the version unchanged.
        crate::failure(&runtime, error).await;
        assert_eq!(runtime.status()["reason"]["de"], why);
        if key == "active" {
            assert_eq!(read_world(&dir)["marks"], 0, "what still runs was cut off");
        }
        change_world(&dir, |w| w["active"] = json!(0));
        assert_eq!(settled(&dir, &runtime, key), 2);
        fs::remove_dir_all(dir).unwrap();
    }
}

/// The chart runs the backup server on its own. A version whose image for it does not start is no success, and a way
/// back never waits for it: it may be what was broken before.
#[tokio::test]
async fn a_part_that_runs_on_its_own_and_does_not_start_undoes_the_switch() {
    let next = ["a2", "b2", "c2", "d1", "e2", "f1"];
    let (dir, runtime) = booked("part", next, |w| {
        let (name, object) = workload(
            "Deployment",
            "synthetic-backups",
            1,
            json!({"containers": [{"name": "rest-server", "image": image("rest", "e1")}]}),
        );
        w["objects"][name] = object;
        w["stuck"] = json!("synthetic-backups");
    })
    .await;
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "backup server"), 1);
    assert_eq!(runtime.status()["phase"], "recovered");
    assert_eq!(
        digest_in(
            &read_world(&dir),
            "deployment/synthetic-backups",
            "rest-server"
        ),
        digest_text("e1")
    );
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn another_installation_in_the_namespace_keeps_its_images() {
    let (dir, runtime) = booked("neighbour", NEW, |w| {
        let same = json!({"containers": [{"name": "api", "image": image("api", "a1")}]});
        let other = json!({"app.kubernetes.io/instance": "other"});
        let (name, mut object) = workload("StatefulSet", "other-app", 1, same.clone());
        object["metadata"]["labels"] = other.clone();
        w["objects"][name] = object;
        let (name, mut object) = workload("CronJob", "other-check", 0, same);
        object["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"] = other;
        w["objects"][name] = object;
        // Argo CD writes the name of its own application on the object; the pods carry the release.
        let app = &mut w["objects"]["statefulset/synthetic-app"];
        app["metadata"]["labels"] = json!({"app.kubernetes.io/instance": "tracked-as-something"});
        app["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/instance"] =
            json!("synthetic");
    })
    .await;
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "neighbour"), 2);
    let world = read_world(&dir);
    for object in ["statefulset/other-app", "cronjob/other-check"] {
        assert_eq!(
            digest_in(&world, object, "api"),
            digest_text("a1"),
            "{object}"
        );
    }
    fs::remove_dir_all(dir).unwrap();
}

/// A change of the chart whose new service never came up leaves the deployment naming another image than the pod.
#[tokio::test]
async fn a_renewal_ends_also_where_the_deployment_names_something_else() {
    let cases = [
        ("named", json!(["f3"]), false, 2, "f2"),
        ("named-broken", json!(["f2", "f3"]), false, 1, "f3"),
        ("overwritten", json!([]), true, 1, "f4"),
    ];
    for (name, broken, rewrites, expected, left) in cases {
        let (dir, mut runtime) = booked(name, RENEWS_TOO, |w| {
            // Where somebody writes over it, the new one never comes up, so the old one lives to see that.
            w["renews"] = json!(!rewrites);
            w["broken"] = broken;
            w["rewrites"] = json!(rewrites);
            if !rewrites {
                w["objects"]["deployment/synthetic-updater"]["spec"]["template"]["spec"]["containers"]
                    [0]["image"] = json!(image("updater", "f3"));
            }
        })
        .await;
        runtime.minute = Duration::from_millis(200);
        // No handling of the error: the process that Kubernetes ended for the new one does nothing any more.
        let _ = run(&runtime).await;
        let runtime = carry_on(&dir, runtime).await;
        assert_eq!(settled(&dir, &runtime, name), expected);
        assert_eq!(
            digest_in(&read_world(&dir), "deployment/synthetic-updater", "updater"),
            digest_text(left),
            "{name}"
        );
        fs::remove_dir_all(dir).unwrap();
    }
}

#[tokio::test]
async fn replicas_that_somebody_sets_back_end_the_stop_at_once() {
    let (dir, mut runtime) = booked("heals", NEW, |w| w["heals"] = json!(true)).await;
    runtime.minute = Duration::from_millis(100);
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "heals"), 1);
    assert_eq!(
        runtime.status()["reason"]["de"],
        "Am Server wurde gleichzeitig etwas geändert.",
        "{}",
        runtime.status()
    );
    fs::remove_dir_all(dir).unwrap();
}

/// What `serve` does for a renewal that is open at the start: it goes on at once, not after the first pause, and the
/// operation is taken until then.
#[tokio::test]
async fn an_open_renewal_goes_on_at_once_when_the_service_starts() {
    let dir = installation("start");
    let mut runtime = service(&dir);
    take(&runtime, &release(1, OLD)).await;
    let image = runtime.itself.as_ref().unwrap().image.clone();
    runtime.change(|s| s.renewal = Some(image)).unwrap();
    // A first pause of this length would never pass.
    runtime.tick = Duration::from_secs(60);
    let runtime = Arc::new(runtime);
    let held = runtime.operation.clone().try_lock_owned().unwrap();
    let worker = tokio::spawn(crate::finish(runtime.clone(), Some(held)));
    let started = Instant::now();
    while runtime.state.lock().unwrap().renewal.is_some() || runtime.operation.try_lock().is_err() {
        assert!(started.elapsed() < Duration::from_secs(10), "not at once");
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
    worker.abort();
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn cancelling_a_deferred_daily_booking_consumes_the_day_and_confirmation() {
    let (dir, runtime) = booked("consume-day", NEW, |w| w["in_use"] = json!(3)).await;
    let booked = runtime.state.lock().unwrap().plan.clone().unwrap();
    runtime.cancel(&booked.id).unwrap();
    let offer = runtime.status()["offer"].as_str().unwrap().to_owned();
    assert_ne!(offer, booked.offer);
    assert!(runtime.schedule(&booked.offer, None).is_err());

    // A download lasting past the hour does not use up a day. A real booking
    // persists the day in the same write and keeps the pin an old service checks.
    let now = Utc::now();
    let earlier = now - chrono::Duration::hours(1);
    let set_hour = |time| {
        runtime
            .change(|s| {
                s.mode = Mode::Automatic;
                s.hour = chrono::Timelike::hour(time) as u8;
            })
            .unwrap();
    };
    set_hour(&earlier);
    assert!(runtime.daily(2, earlier).await.unwrap().is_none());
    assert!(runtime.status()["plan"].is_null());
    assert!(runtime.state.lock().unwrap().attempted_day.is_empty());
    set_hour(&now);
    let before = runtime.written.lock().unwrap().len();
    let plan = runtime.daily(2, now).await.unwrap().unwrap();
    assert_eq!(runtime.written.lock().unwrap().len() - before, 1);
    assert_eq!(plan.offer, booked.offer);
    assert_eq!(plan.end, (now.timestamp().div_euclid(3600) + 1) * 3600);
    let today = now.format("%Y-%m-%d").to_string();
    let state = service(&dir).state.into_inner().unwrap();
    assert_eq!(state.attempted_day, today);
    assert_eq!(state.plan.as_ref(), Some(&plan));
    round(&runtime).await;
    let runtime = service(&dir);
    runtime.cancel(&plan.id).unwrap();
    assert_eq!(service(&dir).state.lock().unwrap().attempted_day, today);
    assert!(runtime.schedule(&offer, None).is_err());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_return_does_not_release_a_failed_higher_version() {
    let (dir, runtime) = booked("hold-through-return", NEW, |_| ()).await;
    round(&runtime).await;
    let mut later = NEW;
    later[0] = "a3";
    take(&runtime, &release(3, later)).await;
    runtime.download().await.unwrap();
    runtime.install(3).await.unwrap();
    change_world(&dir, |w| w["free"] = json!(0));
    round(&runtime).await;
    assert_eq!(runtime.status()["held_sequence"], 3);
    change_world(&dir, |w| w["free"] = json!(5_000_000));
    runtime.rollback(1).await.unwrap();
    let status = service(&dir).status();
    assert_eq!(status["current"]["sequence"], 1);
    assert_eq!(status["held_sequence"], 3);
    assert_eq!(status["held_by_choice"], false);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn an_unstarted_renewal_cannot_outlive_its_window() {
    let (dir, runtime) = booked("renew-expired", RENEWS_TOO, |w| w["renews"] = json!(true)).await;
    runtime
        .change(|s| {
            s.renewal = Some(image("updater", "f2"));
            let plan = s.plan.as_mut().unwrap();
            plan.start -= 3601;
            plan.end -= 3601;
        })
        .unwrap();
    let runtime = service(&dir);
    let _ = runtime.renew().await;
    assert_eq!(
        digest_in(&read_world(&dir), "deployment/synthetic-updater", "updater"),
        digest_text("f1")
    );
    assert_eq!(runtime.status()["outcome"], "missed");
    assert!(runtime.state.lock().unwrap().renewal.is_none());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_stored_proof_cannot_be_replaced_after_an_older_offer_was_discarded() {
    let dir = installation("same-number");
    let runtime = service(&dir);
    take(&runtime, &release(1, NEW)).await;
    let mut installed = release(2, OLD);
    installed.expires = 1;
    take(&runtime, &installed).await;
    let proof = runtime.status()["current_sha256"].clone();
    let changed = release(2, NEW);
    assert!(give(&runtime, &changed).await.is_err());
    assert_eq!(service(&dir).status()["current_sha256"], proof);
    fs::remove_dir_all(dir).unwrap();
}

// Write only fields understood by the shipped service, without using the new state writer.
fn old_state(dir: &Path, data: Value) -> PathBuf {
    let path = dir.join("root/updater/state.json");
    fs::write(&path, serde_json::to_vec(&data).unwrap()).unwrap();
    path
}

#[tokio::test]
async fn an_older_download_is_removed_from_the_file_before_a_downgrade() {
    let dir = installation("old-download");
    let running = release(3, OLD);
    let path = old_state(
        &dir,
        json!({"current": running, "highest_sequence": 3,
        "texts":{"3":crate::model::text_sum(&sign(&running)).unwrap()},
        "candidate": sign(&release(2, NEW)), "downloaded": 2, "phase":"downloaded"}),
    );
    let runtime = service(&dir);
    assert!(runtime.status()["candidate"].is_null());
    let saved: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    assert!(saved["candidate"].is_null() && saved["downloaded"].is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn the_shipped_opening_with_a_started_booking_is_a_deferral() {
    let (dir, runtime) = booked("old-opening", NEW, |_| ()).await;
    let plan = runtime.status()["plan"].clone();
    let state = runtime.state.lock().unwrap().clone();
    let path = old_state(
        &dir,
        json!({"current":state.current, "highest_sequence":2,
        "texts":state.texts, "candidate":state.candidate,"downloaded":2, "phase":"opening",
        "outcome":"started","last_plan":plan, "mode":"download"}),
    );
    let runtime = service(&dir);
    let saved: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    assert_eq!(saved["plan"], plan);
    assert!(saved["reason"]["wait"] == true && saved["last_plan"].is_null());
    runtime.recover(true).await.unwrap();
    assert_eq!(runtime.status()["phase"], "waiting");
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "old opening"), 2);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn recognising_a_running_image_cannot_replace_a_known_signed_text() {
    let dir = installation("recognise-text");
    let runtime = service(&dir);
    let original = release(1, OLD);
    let proof = crate::model::text_sum(&sign(&original)).unwrap();
    runtime
        .change(|s| {
            s.highest_sequence = 1;
            s.texts.insert(1, proof.clone());
        })
        .unwrap();
    let mut changed = original.clone();
    changed.notes = "Different".into();
    assert!(give(&runtime, &changed).await.is_err());
    assert_eq!(runtime.state.lock().unwrap().texts[&1], proof);
    assert!(runtime.status()["current"].is_null());
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn after_restart_a_foreign_claim_cannot_decide_the_proton_contract() {
    let dir = installation("unseen");
    let runtime = service(&dir);
    take(&runtime, &with_proton(1, OLD, "aa")).await;
    take(&runtime, &release(2, NEW)).await;
    runtime.download().await.unwrap();
    runtime
        .schedule(runtime.status()["offer"].as_str().unwrap(), None)
        .unwrap();
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"][BUSY] = json!(OTHER)
    });
    let runtime = service(&dir);
    round(&runtime).await;
    assert!(runtime.status()["plan"].is_object());
    assert!(runtime.status()["held_sequence"].is_null());
    change_world(&dir, |w| {
        w["objects"][APP]["metadata"]["annotations"] = json!({})
    });
    round(&runtime).await;
    assert_eq!(settled(&dir, &runtime, "seen"), 2);
    fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn a_failed_return_keeps_both_images_and_the_candidate_until_done() {
    let (dir, runtime) = booked("return-later", RENEWS_TOO, |w| {
        w["objects"]["deployment/synthetic-updater"]["spec"]["template"]["spec"]["containers"][0]
            ["image"] = json!(image("updater", "f3"));
        w["broken"] = json!(["f2", "f3"]);
        w["refuse_return"] = json!(true);
    })
    .await;
    round(&runtime).await;
    let runtime = Arc::new(service(&dir));
    let current = &runtime.itself.as_ref().unwrap().image;
    let desired = || digest_in(&read_world(&dir), "deployment/synthetic-updater", "updater");
    assert_eq!(current, &image("updater", "f1"));
    assert_eq!(desired(), digest_text("f2"));
    let pods = running_pods(&read_world(&dir), "synthetic-updater");
    assert_eq!(pods.len(), 2);
    assert!(
        pods.iter()
            .any(|p| p["spec"]["containers"][0]["image"] == *current)
    );
    let next = release(3, NEW);
    let offer = crate::Request::Offer {
        release: sign(&next),
    };
    for request in [offer, crate::Request::Check] {
        assert_eq!(crate::answer(&runtime, request).await["ok"], false);
    }
    assert!(give(&runtime, &next).await.is_err());
    assert_eq!(runtime.status()["candidate"]["sequence"], 2);
    assert!(runtime.renew().await.is_err());
    change_world(&dir, |w| w["refuse_return"] = json!(false));
    let runtime = restart(&dir).await;
    assert_eq!(settled(&dir, &runtime, "return after failure"), 1);
    assert_eq!(runtime.status()["message"], RENEW_FAILED);
    assert_eq!(desired(), digest_text("f3"));
    assert_eq!(read_world(&dir)["renewals"], 1);
    fs::remove_dir_all(dir).unwrap();
}

#[path = "cluster_night_tests.rs"]
mod night;
