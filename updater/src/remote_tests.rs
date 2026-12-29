use super::*;

fn installation(label: &str) -> Arc<Runtime> {
    let mut runtime = Arc::try_unwrap(tests::data_folder(label, 1)).ok().unwrap();
    let root = &runtime.root;
    fs::write(root.join(".lumen-install.json"),json!({"format":1,"host_dir":root,"name":"synthetic","origin":"https://home.invalid:18443"}).to_string()).unwrap();
    let ca = root.join("caddy-data/caddy/pki/authorities/local");
    fs::create_dir_all(&ca).unwrap();
    fs::write(ca.join("root.crt"), "public root").unwrap();
    let docker = root.join("docker");
    fs::write(
        &docker,
        r#"#!/bin/sh
echo "$*" >> calls
case "$*" in
 "image inspect old") ;;
 "image inspect "*) if [ -e unavailable ]; then exit 1; fi ;;
 "pull "*) if [ -e hanging ]; then sleep 3; fi; if [ -e unavailable ]; then exit 1; fi ;;
 "compose "*"update-probe protocol") echo 1 ;;
 "compose "*"update-probe health") if [ ! -e previous ]; then echo server-remote; fi ;;
 "inspect "*) exit 1 ;;
 "network ls"*) echo synthetic-remote-tailscale ;;
 "network connect"*) rm -f detached ;;
 "compose "*"ps -q web"*) echo web-id ;;
 "network inspect"*) if [ ! -e detached ]; then echo web-id; fi ;;
 "ps "*"name=^/synthetic-remote-tailscale-web$"*"ancestor="*) if [ -f relay ] && [ ! -e renewed ]; then echo web-id; fi ;;
 "ps "*"name=^/synthetic-remote-tailscale-web$"*) if [ -f relay ]; then echo web-id; fi ;;
 "ps "*"ancestor=old") if [ -f running ] && [ -f old ]; then echo existing; fi ;;
 "ps "*"ancestor="*) if [ -f running ] && [ ! -f old ]; then echo existing; fi ;;
 "ps "*) if [ -f running ]; then echo existing; fi ;;
 "run "*"--name synthetic-remote-tailscale-web "*) rm -f renewed; touch relay ;;
 "run "*" old "*) touch old running ;;
 "run --rm "*) if [ -e broken ]; then exit 1; fi ;;
 "run "*) rm -f old; touch running ;;
 "rm -f web-id") rm -f relay ;;
 "rm "*) rm -f running ;;
 *" netbird status --json"*) if [ -f expired ]; then echo '{"daemonStatus":"SessionExpired"}'; exit 0; fi; echo '{"management":{"connected":true},"fqdn":"lumen.network.test."}' ;;
 *" status --json"*)
   if [ -e approval ]; then echo '{"BackendState":"NeedsMachineAuth"}'
   elif [ -e delayed ]; then echo '{"BackendState":"Starting"}'
   elif [ -e expired ] || [ -e refuse ]; then echo '{"BackendState":"NeedsLogin"}'
   else echo '{"BackendState":"Running","Self":{"DNSName":"lumen.example.ts.net."}}'; fi ;;
 *" serve "*) if [ -e nohttps ]; then exit 1; fi ;;
 *" up "*) if [ -e refuse ]; then echo refused >&2; exit 1; fi; if [ -e approval ]; then exit 1; fi ;;
esac
"#,
    )
    .unwrap();
    fs::set_permissions(&docker, fs::Permissions::from_mode(0o700)).unwrap();
    runtime.programs = format!("{}:/usr/bin:/bin", root.display());
    runtime.itself = Some(renewal::Itself {
        id: "id".into(),
        name: "synthetic-updater".into(),
        image: "updater-test".into(),
        package: None,
    });
    runtime.tick = Duration::from_millis(15);
    runtime.minute = Duration::from_millis(600);
    Arc::new(runtime)
}

async fn ask(runtime: &Arc<Runtime>, request: Value) -> Value {
    let msg = serde_json::from_value(json!({"action":"remote","request":request}))
        .expect("private access contract");
    let reply = answer(runtime, msg).await;
    assert!(!reply.to_string().contains("fictional-value"));
    reply
}
async fn wait(runtime: &Arc<Runtime>, id: &str, state: &str) -> Value {
    tokio::time::timeout(Duration::from_secs(6), async {
        loop {
            let reply = ask(runtime, json!({"op":"sync"})).await;
            if let Some(row) = reply["data"]["providers"]
                .as_array()
                .unwrap()
                .iter()
                .find(|r| r["id"] == id && r["state"] == state)
            {
                return row.clone();
            }
            tokio::time::sleep(runtime.tick).await;
        }
    })
    .await
    .expect("provider did not reach requested state")
}

#[tokio::test]
async fn remote_docker_lifecycle() {
    let rt = installation("remote-life");
    let provider = "tailscale";
    let row = wait(&rt, provider, "off").await;
    assert!(row["bytes"].as_u64().unwrap() > 0);
    assert!(
        fs::read_to_string(rt.root.join("calls"))
            .unwrap()
            .lines()
            .all(|l| l.starts_with("image inspect "))
    );
    assert_eq!(row["download"], false);
    let start = json!({"op":"enable","provider":provider,"key":"fictional-value","revision":0});
    assert_eq!(ask(&rt, start.clone()).await["ok"], true);
    assert_eq!(ask(&rt, start).await["ok"], false);
    let row = wait(&rt, provider, "online").await;
    assert_eq!(row["address"], "https://lumen.example.ts.net");
    let calls = fs::read_to_string(rt.root.join("calls")).unwrap();
    for word in [
        "tailscale/tailscale@sha256:",
        "--tun=userspace-networking",
        "--auth-key=file:",
        "--cap-drop",
        "container:",
        "forward-web tls",
        "lumen-web:18443",
        "lumen.example.ts.net",
        "serve --bg",
    ] {
        assert!(calls.contains(word), "{word} missing");
    }
    for word in [
        "fictional-value",
        "/dev/net/tun",
        "NET_ADMIN",
        "--privileged",
        "-p ",
        "--network host",
        "docker.sock",
        "funnel",
        "--advertise-routes",
    ] {
        assert!(!calls.contains(word));
    }
    assert!(!rt.home.join("remote/tailscale/enroll/key").exists());
    assert!(
        !fs::read_to_string(rt.home.join("remote/tailscale.json"))
            .unwrap()
            .contains("fictional-value")
    );
    assert_eq!(
        ask(
            &rt,
            json!({"op":"disable","provider":provider,"revision":row["revision"]})
        )
        .await["ok"],
        true
    );
    let row = wait(&rt, provider, "off").await;
    assert_eq!(row["retained"], true);
    assert_eq!(
        ask(
            &rt,
            json!({"op":"forget","provider":provider,"revision":row["revision"]})
        )
        .await["ok"],
        true
    );
    assert_eq!(wait(&rt, provider, "off").await["retained"], false);
    fs::remove_dir_all(&rt.root).unwrap();
}

#[tokio::test]
async fn remote_rejected_login_drops_the_single_use_key() {
    let rt = installation("remote-login");
    fs::write(rt.root.join("refuse"), "").unwrap();
    assert_eq!(
        ask(
            &rt,
            json!({"op":"enable","provider":"tailscale","key":"fictional-value","revision":0})
        )
        .await["ok"],
        true
    );
    wait(&rt, "tailscale", "login").await;
    assert!(!rt.home.join("remote/tailscale/enroll/key").exists());
    fs::remove_dir_all(&rt.root).unwrap();
}

#[tokio::test]
async fn remote_restart_and_repair_use_the_existing_identity() {
    let rt = installation("remote-restart");
    let provider = "tailscale";
    assert_eq!(
        ask(
            &rt,
            json!({"op":"enable","provider":provider,"revision":0,"key":"fictional-value"})
        )
        .await["ok"],
        true
    );
    wait(&rt, provider, "online").await;
    rt.resume_remote();
    let row = wait(&rt, provider, "online").await;
    fs::remove_file(rt.root.join("running")).unwrap();
    tokio::time::timeout(Duration::from_secs(3), async {
        while !rt.root.join("running").is_file() {
            tokio::time::sleep(rt.tick).await;
        }
    })
    .await
    .expect("missing container was not replaced");
    wait(&rt, provider, "online").await;
    let calls = fs::read_to_string(rt.root.join("calls")).unwrap();
    assert_eq!(calls.matches("--auth-key=file:").count(), 1);
    assert_eq!(
        ask(
            &rt,
            json!({"op":"disable","provider":provider,"revision":row["revision"]})
        )
        .await["ok"],
        true
    );
    wait(&rt, provider, "off").await;
    fs::remove_dir_all(&rt.root).unwrap();
}

#[tokio::test]
async fn remote_cancel_before_login_discards_the_key() {
    let rt = installation("remote-cancel");
    let provider = "tailscale";
    let start = ask(
        &rt,
        json!({"op":"enable","provider":provider,"revision":0,"key":"fictional-value"}),
    )
    .await;
    let path = rt.home.join("remote/tailscale/enroll/key");
    assert_eq!(
        fs::metadata(&path).unwrap().permissions().mode() & 0o777,
        0o600
    );
    assert_eq!(ask(&rt,json!({"op":"disable","provider":provider,"revision":start["data"]["providers"][0]["revision"]})).await["ok"],true);
    wait(&rt, provider, "off").await;
    assert!(!path.exists());
    fs::remove_dir_all(&rt.root).unwrap();
}

#[tokio::test]
async fn remote_two_networks_have_separate_keys_and_destinations() {
    let rt = installation("remote-together");
    for invalid in [
        "http://insecure.invalid",
        "https://name@host.invalid",
        "https://host.invalid/path",
        "https://host.invalid?key=bad",
    ] {
        assert_eq!(ask(&rt,json!({"op":"enable","provider":"netbird","management":invalid,"key":"fictional-value","revision":0})).await["ok"],false);
    }
    for (provider, management) in [
        ("tailscale", ""),
        ("netbird", "https://control.example.invalid:8443"),
    ] {
        assert_eq!(ask(&rt,json!({"op":"enable","provider":provider,"management":management,"key":"fictional-value","revision":0})).await["ok"],true);
    }
    wait(&rt, "tailscale", "online").await;
    let nb = wait(&rt, "netbird", "online").await;
    assert_eq!(nb["address"], "https://lumen.network.test:18443");
    let calls = fs::read_to_string(rt.root.join("calls")).unwrap();
    for word in [
        "--setup-key-file",
        "--management-url",
        "https://control.example.invalid:8443",
        "--disable-client-routes",
        "--disable-server-routes",
        "NB_NETSTACK_SKIP_PROXY=true",
        "container:synthetic-remote-netbird",
        "netbirdio/netbird@sha256:",
        "forward-web pass lumen-web:18443",
    ] {
        assert!(calls.contains(word), "missing {word}");
    }
    assert!(!calls.contains("fictional-value"));
    assert!(!rt.home.join("remote/netbird/enroll/key").exists());
    for provider in ["netbird", "tailscale"] {
        if provider == "tailscale" {
            wait(&rt, provider, "online").await;
        }
        ask(
            &rt,
            json!({"op":"disable","provider":provider,"revision":1}),
        )
        .await;
        wait(&rt, provider, "off").await;
    }
    fs::remove_dir_all(&rt.root).unwrap();
}

fn cluster_installation(label: &str) -> Arc<Runtime> {
    let mut rt = Arc::try_unwrap(installation(label)).ok().unwrap();
    let root = rt.root.clone();
    let kube = root.join("kubectl");
    fs::write(&kube, r#"#!/bin/sh
echo "$*" >> calls
case "$*" in
 "get "*"pod/synthetic-remote-"*"-pull"*) if [ -s pull ]; then cat pull; fi ;;
 "get "*"pod/synthetic-remote-"*) if [ -s pod ]; then cat pod; fi ;;
 "create "*) cat > spec
   if grep -q -- '-pull"' spec; then
     if [ -e unavailable ]; then exit 1; fi
     cp spec preload
     id=$(sed 's/.*"li.lumen.remote":"\([a-z]*\)".*/\1/' spec)
     echo '{"metadata":{"labels":{"li.lumen.remote":"'"$id"'","app.kubernetes.io/instance":"synthetic"}},"spec":{"containers":[{"name":"peer"}]},"status":{"phase":"Succeeded","containerStatuses":[{"name":"peer","imageID":"loaded","state":{"terminated":{"exitCode":0}}}]}}' >pull
   else cp spec pod; fi ;;
 "delete "*"-pull "*) : >pull ;;
 "delete "*) : >pod ;;
 "exec "*" netbird status --json"*) echo '{"management":{"connected":true},"fqdn":"lumen.network.test."}' ;;
 "exec "*" status --json"*) echo '{"BackendState":"Running","Self":{"DNSName":"lumen.example.ts.net."}}' ;;
 "exec "*) ;;
 *) exit 1 ;;
esac
"#).unwrap();
    fs::set_permissions(&kube, fs::Permissions::from_mode(0o700)).unwrap();
    rt.cluster = Some(crate::cluster::Cluster::fixture("https://192.0.2.1"));
    Arc::new(rt)
}

#[tokio::test]
async fn remote_cluster_pair_uses_only_its_own_volume_paths_and_web() {
    let mut runtime = cluster_installation("remote-cluster");
    let root = runtime.root.clone();
    let req = |p: &str| json!({"op":"enable","provider":p,"key":"fictional-value","revision":0});
    assert_eq!(
        ask(&runtime, json!({"op":"sync"})).await["data"]["providers"][1]["state"],
        "domain"
    );
    assert_eq!(ask(&runtime, req("netbird")).await["ok"], false);
    assert!(!root.join("calls").exists());
    for id in ["tailscale", "netbird"] {
        if id == "netbird" {
            Arc::get_mut(&mut runtime).unwrap().cluster =
                Some(crate::cluster::Cluster::fixture("https://home.example.net"));
        }
        assert_eq!(ask(&runtime, req(id)).await["ok"], true);
        let row = wait(&runtime, id, "online").await;
        let pod: Value = serde_json::from_slice(&fs::read(root.join("pod")).unwrap()).unwrap();
        if id == "tailscale" {
            let state = runtime.home.join("remote/tailscale.json");
            let mut saved: Value = serde_json::from_slice(&fs::read(&state).unwrap()).unwrap();
            saved["digest"] = json!("old");
            fs::write(&state, saved.to_string()).unwrap();
            let mut old = pod.clone();
            old["spec"]["containers"][0]["image"] = json!("old");
            old["metadata"]["annotations"]["li.lumen.images"] = json!("old updater-test");
            fs::write(root.join("pod"), old.to_string()).unwrap();
            fs::write(root.join("unavailable"), "").unwrap();
            runtime.resume_remote();
            tokio::time::sleep(runtime.minute).await;
            let now = ask(&runtime, json!({"op":"sync"})).await;
            assert_eq!(
                now["data"]["providers"][0]["state"], "online",
                "the old pod serves"
            );
            let existing: Value =
                serde_json::from_slice(&fs::read(root.join("pod")).unwrap()).unwrap();
            assert_eq!(
                existing["spec"]["containers"][0]["image"], "old",
                "the old pod must survive a failed pull"
            );
            assert!(
                !fs::read_to_string(root.join("calls"))
                    .unwrap()
                    .contains("delete --namespace=space pod/synthetic-remote-tailscale ")
            );
            fs::remove_file(root.join("unavailable")).unwrap();
            until(&runtime, "the pod was never swapped", || {
                fs::read(root.join("pod"))
                    .ok()
                    .and_then(|p| serde_json::from_slice::<Value>(&p).ok())
                    .is_some_and(|now| now == pod)
            })
            .await;
            wait(&runtime, id, "online").await;
            let load: Value =
                serde_json::from_slice(&fs::read(root.join("preload")).unwrap()).unwrap();
            assert_eq!(load["spec"]["volumes"], json!([]));
            assert_eq!(
                load["spec"]["containers"][0]["command"],
                json!(["tailscale", "version"])
            );
            assert_eq!(fs::metadata(root.join("pull")).unwrap().len(), 0);
            assert_eq!(
                serde_json::from_slice::<Value>(&fs::read(root.join("pod")).unwrap()).unwrap(),
                pod
            );
        }
        let spec = &pod["spec"];
        let containers = spec["containers"].as_array().unwrap();
        assert_eq!(containers.len(), 2);
        assert_eq!(spec["automountServiceAccountToken"], false);
        assert_eq!(
            spec["volumes"][0]["persistentVolumeClaim"]["claimName"],
            "synthetic-updater"
        );
        assert_eq!(spec["securityContext"]["runAsUser"], 10001);
        assert_eq!(
            containers[0]["volumeMounts"][1]["subPath"],
            format!("updater/remote/{id}/enroll")
        );
        assert_eq!(containers[0]["volumeMounts"][1]["readOnly"], true);
        assert!(containers[1]["volumeMounts"].is_null());
        assert_eq!(containers[1]["image"], "updater-test");
        for c in containers {
            assert_eq!(c["securityContext"]["capabilities"]["drop"], json!(["ALL"]));
            assert_eq!(c["securityContext"]["allowPrivilegeEscalation"], false);
        }
        let (target, address) = if id == "tailscale" {
            ("synthetic-web:80", "https://lumen.example.ts.net")
        } else {
            ("home.example.net:443", "https://home.example.net:8443")
        };
        assert_eq!(row["address"], address);
        assert_eq!(
            containers[1]["args"],
            json!(["forward-web", "pass", target, "-", "8443"])
        );
        for forbidden in [
            "fictional-value",
            "hostNetwork",
            "NET_ADMIN",
            "hostPath",
            "docker.sock",
        ] {
            assert!(!pod.to_string().contains(forbidden));
        }
        assert!(
            !runtime
                .home
                .join(format!("remote/{id}/enroll/key"))
                .exists()
        );
        assert_eq!(
            ask(&runtime, json!({"op":"disable","provider":id,"revision":1})).await["ok"],
            true
        );
        wait(&runtime, id, "off").await;
        assert_eq!(fs::metadata(root.join("pod")).unwrap().len(), 0);
    }
    let calls = fs::read_to_string(root.join("calls")).unwrap();
    assert!(!calls.contains("fictional-value"));
    assert!(
        calls.contains("exec --namespace=space synthetic-remote-netbird -c peer -- netbird up")
    );
    fs::remove_dir_all(root).unwrap();
}

/// The sign-in has a deadline and its key counts once, so a slow line must not spend both on the image.
#[tokio::test]
async fn remote_cluster_has_the_image_before_the_key_is_used() {
    let rt = cluster_installation("remote-cluster-fetch");
    let enable = |revision: u64| json!({"op":"enable","provider":"tailscale","key":"fictional-value","revision":revision});
    fs::write(rt.root.join("unavailable"), "").unwrap();
    assert_eq!(ask(&rt, enable(0)).await["ok"], true);
    tokio::time::timeout(Duration::from_secs(3), async {
        while ask(&rt, json!({"op":"sync"})).await["data"]["providers"][0]["state"] == "starting" {
            tokio::time::sleep(rt.tick).await;
        }
    })
    .await
    .unwrap();
    let row = ask(&rt, json!({"op":"sync"})).await["data"]["providers"][0].clone();
    assert_eq!(row["state"], "failed", "started without its image");
    assert!(!calls(&rt).contains("tailscale up") && !rt.root.join("pod").exists());
    fs::remove_file(rt.root.join("unavailable")).unwrap();
    assert_eq!(
        ask(&rt, enable(row["revision"].as_u64().unwrap())).await["ok"],
        true
    );
    wait(&rt, "tailscale", "online").await;
    // A pod that is lost later comes back without the registry: the node has its image.
    fs::write(rt.root.join("unavailable"), "").unwrap();
    fs::write(rt.root.join("pod"), "").unwrap();
    until(&rt, "the lost pod did not come back", || {
        fs::metadata(rt.root.join("pod")).is_ok_and(|pod| pod.len() > 0)
    })
    .await;
    wait(&rt, "tailscale", "online").await;
    finish(&rt).await;
}

pub(crate) async fn connected(label: &str) -> Arc<Runtime> {
    let rt = installation(label);
    let start = json!({"op":"enable","provider":"tailscale","key":"fictional-value","revision":0});
    assert_eq!(ask(&rt, start).await["ok"], true);
    wait(&rt, "tailscale", "online").await;
    fs::write(rt.root.join("calls"), "").unwrap();
    rt
}

async fn finish(rt: &Arc<Runtime>) {
    let revision = ask(rt, json!({"op":"sync"})).await["data"]["providers"][0]["revision"].clone();
    assert_eq!(
        ask(
            rt,
            json!({"op":"disable","provider":"tailscale","revision":revision})
        )
        .await["ok"],
        true
    );
    wait(rt, "tailscale", "off").await;
    fs::remove_dir_all(&rt.root).unwrap();
}

#[tokio::test]
async fn remote_restart_waits_for_a_late_provider_without_another_key() {
    let rt = connected("remote-late").await;
    fs::write(rt.root.join("delayed"), "").unwrap();
    rt.resume_remote();
    tokio::time::sleep(rt.minute * 2).await;
    let row = ask(&rt, json!({"op":"sync"})).await["data"]["providers"][0].clone();
    assert_eq!(row["state"], "offline");
    assert_eq!(row["address"], "https://lumen.example.ts.net");
    assert!(row["retained"] == true);
    fs::remove_file(rt.root.join("delayed")).unwrap();
    wait(&rt, "tailscale", "online").await;
    let calls = fs::read_to_string(rt.root.join("calls")).unwrap();
    assert!(!calls.contains("--auth-key") && !calls.contains("rm -f"));
    finish(&rt).await;
}

#[tokio::test]
async fn remote_repair_keeps_a_slow_client_running_until_it_has_a_name() {
    let rt = connected("remote-warmup").await;
    fs::remove_file(rt.root.join("running")).unwrap();
    fs::remove_file(rt.root.join("relay")).unwrap();
    fs::write(rt.root.join("delayed"), "").unwrap();
    rt.resume_remote();
    tokio::time::sleep(rt.minute * 2).await;
    fs::remove_file(rt.root.join("delayed")).unwrap();
    wait(&rt, "tailscale", "online").await;
    let calls = fs::read_to_string(rt.root.join("calls")).unwrap();
    assert_eq!(
        calls.matches("--name synthetic-remote-tailscale ").count(),
        1
    );
    assert!(rt.root.join("relay").exists());
    finish(&rt).await;
}

#[tokio::test]
async fn remote_accepted_key_is_not_needed_again_if_dns_takes_longer() {
    let rt = installation("remote-dns");
    fs::write(rt.root.join("delayed"), "").unwrap();
    ask(
        &rt,
        json!({"op":"enable","provider":"tailscale","key":"fictional-value","revision":0}),
    )
    .await;
    let row = wait(&rt, "tailscale", "failed").await;
    assert_eq!(row["retained"], true);
    assert!(!rt.home.join("remote/tailscale/enroll/key").exists());
    fs::remove_dir_all(&rt.root).unwrap();
}

fn saved(rt: &Runtime) -> Value {
    serde_json::from_slice(&fs::read(rt.home.join("remote/tailscale.json")).unwrap()).unwrap()
}
fn calls(rt: &Runtime) -> String {
    fs::read_to_string(rt.root.join("calls")).unwrap()
}
async fn row(rt: &Arc<Runtime>) -> Value {
    ask(rt, json!({"op":"sync"})).await["data"]["providers"][0].clone()
}
async fn until(rt: &Runtime, what: &str, done: impl Fn() -> bool) {
    tokio::time::timeout(Duration::from_secs(8), async {
        while !done() {
            tokio::time::sleep(rt.tick).await;
        }
    })
    .await
    .expect(what);
}
/// The pair from before a Lumen update, while the provider's new image cannot be had.
async fn outdated(label: &str) -> Arc<Runtime> {
    let rt = connected(label).await;
    let mut state = saved(&rt);
    state["digest"] = json!("old");
    fs::write(rt.home.join("remote/tailscale.json"), state.to_string()).unwrap();
    for mark in ["old", "unavailable"] {
        fs::write(rt.root.join(mark), "").unwrap();
    }
    rt
}

#[tokio::test]
async fn remote_restart_keeps_the_old_pair_until_the_new_image_arrives() {
    let rt = outdated("remote-pull").await;
    // The update of Lumen made a new web container, which nothing has attached yet.
    fs::write(rt.root.join("detached"), "").unwrap();
    rt.resume_remote();
    wait(&rt, "tailscale", "online").await;
    // Several failed downloads and checks later the pair still serves.
    until(&rt, "no further download", || {
        calls(&rt).matches("pull tailscale/").count() > 3
    })
    .await;
    assert_eq!(row(&rt).await["state"], "online", "the old pair serves");
    let seen = calls(&rt);
    assert!(seen.find("network connect").unwrap() < seen.find("pull tailscale/").unwrap());
    assert!(
        !seen.contains("rm -f") && !seen.contains("run -d"),
        "a serving pair was touched: {seen}"
    );
    assert_eq!(saved(&rt)["digest"], "old");
    fs::remove_file(rt.root.join("unavailable")).unwrap();
    until(&rt, "the pair was never swapped", || {
        !rt.root.join("old").exists() && rt.root.join("relay").exists()
    })
    .await;
    assert_ne!(saved(&rt)["digest"], "old");
    wait(&rt, "tailscale", "online").await;
    let seen = calls(&rt);
    assert!(seen.contains("rm -f") && seen.contains("--pull=never"));
    assert!(!seen.contains("--auth-key"));
    finish(&rt).await;
}

#[tokio::test]
async fn remote_old_pair_returns_after_a_reboot_while_the_download_hangs() {
    let rt = outdated("remote-hang").await;
    fs::write(rt.root.join("hanging"), "").unwrap();
    rt.resume_remote();
    wait(&rt, "tailscale", "online").await;
    for gone in ["running", "relay"] {
        fs::remove_file(rt.root.join(gone)).unwrap();
    }
    until(&rt, "the checks stopped for the download", || {
        rt.root.join("relay").exists()
    })
    .await;
    wait(&rt, "tailscale", "online").await;
    let seen = calls(&rt);
    assert!(seen.contains("--entrypoint tailscaled old "));
    assert!(!seen.contains("pull old"));
    finish(&rt).await;
}

#[tokio::test]
async fn remote_renewed_service_keeps_the_old_relay_until_the_client_answers() {
    let rt = connected("remote-renewed").await;
    for mark in ["renewed", "delayed"] {
        fs::write(rt.root.join(mark), "").unwrap();
    }
    rt.resume_remote();
    until(&rt, "the client was never asked", || {
        calls(&rt).matches("status --json").count() > 3
    })
    .await;
    assert!(!calls(&rt).contains("rm -f"), "the serving relay is gone");
    fs::remove_file(rt.root.join("delayed")).unwrap();
    wait(&rt, "tailscale", "online").await;
    tokio::time::sleep(rt.tick * 60).await;
    assert_eq!(
        calls(&rt)
            .matches("--name synthetic-remote-tailscale-web ")
            .count(),
        1
    );
    finish(&rt).await;
}

#[tokio::test]
async fn remote_web_joins_before_anything_is_fetched() {
    let rt = installation("remote-first-pull");
    for mark in ["unavailable", "detached"] {
        fs::write(rt.root.join(mark), "").unwrap();
    }
    ask(
        &rt,
        json!({"op":"enable","provider":"tailscale","key":"fictional-value","revision":0}),
    )
    .await;
    wait(&rt, "tailscale", "failed").await;
    let seen = calls(&rt);
    let joined = seen.find("network connect").expect("web never joined");
    assert!(joined < seen.find("pull tailscale/").unwrap());
    fs::remove_dir_all(&rt.root).unwrap();
}

#[tokio::test]
async fn remote_cluster_recreates_an_ended_pod_and_an_old_relay_without_a_key() {
    let rt = cluster_installation("remote-ended");
    ask(
        &rt,
        json!({"op":"enable","provider":"tailscale","key":"fictional-value","revision":0}),
    )
    .await;
    wait(&rt, "tailscale", "online").await;
    let path = rt.root.join("pod");
    let pod = || -> Value {
        serde_json::from_slice(&fs::read(&path).unwrap_or_default()).unwrap_or_default()
    };
    let made = pod();
    fs::write(rt.root.join("calls"), "").unwrap();
    let creates = || calls(&rt).matches("create ").count();
    let mut ended = [made.clone(), made.clone(), made.clone()];
    ended[0]["status"]["phase"] = json!("Failed");
    ended[1]["status"]["phase"] = json!("Succeeded");
    // After an update of Lumen the relay still runs the previous update service.
    ended[2]["spec"]["containers"][1]["image"] = json!("updater-before");
    ended[2]["metadata"]["annotations"]["li.lumen.images"] = json!("any updater-before");
    for (at, broken) in ended.iter().enumerate() {
        fs::write(&path, broken.to_string()).unwrap();
        until(&rt, "the pod was never replaced", || pod() == made).await;
        tokio::time::sleep(rt.tick * 40).await;
        assert_eq!(creates(), at + 1);
    }
    // A cluster may rewrite the images, for a registry of its own: that pod is the one that was asked for.
    let mut mirrored = made.clone();
    for at in 0..2 {
        mirrored["spec"]["containers"][at]["image"] = json!("mirror.invalid/copy");
    }
    fs::write(&path, mirrored.to_string()).unwrap();
    let checked = calls(&rt).matches("exec ").count();
    until(&rt, "no further check", || {
        calls(&rt).matches("exec ").count() > checked + 2
    })
    .await;
    assert_eq!((creates(), pod()), (3, mirrored));
    assert!(!calls(&rt).contains(" up "));
    assert_eq!(row(&rt).await["state"], "online");
    finish(&rt).await;
}

#[tokio::test]
async fn remote_enrolment_starts_clean_and_keeps_the_service_message() {
    let rt = installation("remote-clean");
    let dir = rt.home.join("remote/netbird/identity");
    fs::create_dir_all(&dir).unwrap();
    fs::write(dir.join("previous"), "unconfirmed").unwrap();
    let mut start = json!({"op":"enable","provider":"netbird","key":"fictional-value","revision":0,"management":"https://control.invalid/path"});
    assert_eq!(
        ask(&rt, start.clone()).await["error"],
        "Ungültige Verwaltungsadresse."
    );
    start["management"] = json!("");
    assert_eq!(ask(&rt, start).await["ok"], true);
    assert!(!dir.join("previous").exists());
    wait(&rt, "netbird", "online").await;
    ask(
        &rt,
        json!({"op":"disable","provider":"netbird","revision":1}),
    )
    .await;
    wait(&rt, "netbird", "off").await;
    fs::remove_dir_all(&rt.root).unwrap();
}

#[tokio::test]
async fn remote_retry_keeps_the_device_that_waits_to_be_allowed() {
    let rt = installation("remote-approval");
    let dir = rt.home.join("remote/tailscale/identity");
    fs::write(rt.root.join("approval"), "").unwrap();
    let mut start =
        json!({"op":"enable","provider":"tailscale","key":"fictional-value","revision":0});
    assert_eq!(ask(&rt, start.clone()).await["ok"], true);
    let row = wait(&rt, "tailscale", "failed").await;
    // Where the client has put the device it asks to have allowed.
    fs::write(dir.join("device"), "waits for its approval").unwrap();
    fs::remove_file(rt.root.join("approval")).unwrap();
    start["revision"] = row["revision"].clone();
    assert_eq!(ask(&rt, start).await["ok"], true);
    assert!(
        dir.join("device").exists(),
        "the next try made a new device"
    );
    wait(&rt, "tailscale", "online").await;
    fs::remove_dir_all(&rt.root).unwrap();
}

#[tokio::test]
async fn remote_serve_failure_is_distinct_from_rejected_credentials() {
    let rt = installation("remote-serve");
    fs::write(rt.root.join("nohttps"), "").unwrap();
    ask(
        &rt,
        json!({"op":"enable","provider":"tailscale","key":"fictional-value","revision":0}),
    )
    .await;
    let row = wait(&rt, "tailscale", "failed").await;
    assert_eq!(row["https_required"], true);
    assert_eq!(row["retained"], true);
    fs::remove_dir_all(&rt.root).unwrap();
}

#[tokio::test]
async fn remote_retry_with_saved_identity_only_asks_for_a_key_after_explicit_rejection() {
    let rt = connected("remote-expiry").await;
    for (flag, want, revision) in [("delayed", "failed", 1), ("expired", "login", 4)] {
        ask(
            &rt,
            json!({"op":"disable","provider":"tailscale","revision":revision}),
        )
        .await;
        wait(&rt, "tailscale", "off").await;
        fs::write(rt.root.join(flag), "").unwrap();
        ask(
            &rt,
            json!({"op":"enable","provider":"tailscale","revision":revision+1}),
        )
        .await;
        let result = wait(&rt, "tailscale", want).await;
        assert_eq!(result["retained"], true);
        fs::remove_file(rt.root.join(flag)).unwrap();
        if revision == 1 {
            ask(
                &rt,
                json!({"op":"enable","provider":"tailscale","revision":3}),
            )
            .await;
            wait(&rt, "tailscale", "online").await;
        }
    }
    fs::remove_dir_all(rt.root.clone()).unwrap();
}

#[tokio::test]
async fn remote_netbird_session_expiry_requires_login() {
    let rt = installation("remote-expired");
    fs::write(rt.root.join("expired"), "").unwrap();
    ask(
        &rt,
        json!({"op":"enable","provider":"netbird","key":"fictional-value","revision":0}),
    )
    .await;
    wait(&rt, "netbird", "login").await;
    fs::remove_dir_all(rt.root.clone()).unwrap();
}
