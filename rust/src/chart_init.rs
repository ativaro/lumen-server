//! `lumen-backend chart-init`: the initialization container of the Helm chart. It creates the installation
//! keys once through the Kubernetes API (only with `LUMEN_BOOTSTRAP_SECRET`), prepares the private folders
//! and waits for PostgreSQL. The native owner migrates the schema afterwards (init container `migrate`).
use base64::{
    Engine,
    engine::general_purpose::{STANDARD, URL_SAFE_NO_PAD},
};
use percent_encoding::{AsciiSet, NON_ALPHANUMERIC, utf8_percent_encode};
use ring::rand::{SecureRandom, SystemRandom};
use serde_json::{Map, Value, json};
use std::{
    os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
    path::Path,
    time::{Duration, SystemTime},
};

const KEYS: [&str; 3] = ["LUMEN_SECRET_KEY", "LUMEN_SETUP_TOKEN", "LUMEN_DB_PASSWORD"];
/// The init container's short-lived API token and the cluster's certificate authority.
const API: &str = "/var/run/secrets/lumen";
/// `urllib.parse.quote(…, safe="")`.
const SEGMENT: &AsciiSet = &NON_ALPHANUMERIC
    .remove(b'-')
    .remove(b'.')
    .remove(b'_')
    .remove(b'~');

/// A Kubernetes API request that did not answer with a document.
#[derive(Debug)]
enum Fault {
    Status(u16),
    Failed(String),
}

fn fault(error: Fault) -> String {
    match error {
        Fault::Status(status) => format!("The Kubernetes API answered HTTP {status}."),
        Fault::Failed(detail) => detail,
    }
}

/// 48 random bytes as URL-safe text, as Python's `secrets.token_urlsafe(48)`.
fn token() -> Result<String, String> {
    let mut bytes = [0u8; 48];
    SystemRandom::new()
        .fill(&mut bytes)
        .map_err(|_| "No random source for the installation keys.".to_owned())?;
    Ok(URL_SAFE_NO_PAD.encode(bytes))
}

/// The installation keys of the Secret `name`: created once, never replaced, and never created anew for
/// existing data. A concurrent creator's keys win.
async fn ensure(
    mut request: impl AsyncFnMut(&'static str, Option<Value>) -> Result<Value, Fault>,
    name: &str,
    namespace: &str,
    initialized: bool,
) -> Result<Vec<String>, String> {
    let secret = match request("GET", None).await {
        Ok(secret) => secret,
        Err(Fault::Status(404)) => {
            if initialized {
                return Err(
                    "Installation keys missing for existing data; restore the original Secret."
                        .into(),
                );
            }
            let mut data = Map::new();
            for key in KEYS {
                data.insert(key.into(), json!(STANDARD.encode(token()?)));
            }
            let secret = json!({"apiVersion":"v1","kind":"Secret","type":"Opaque",
                "metadata":{"name":name,"namespace":namespace,
                    "annotations":{"helm.sh/resource-policy":"keep",
                        "argocd.argoproj.io/sync-options":"Prune=false,Delete=false"}},
                "data":data});
            match request("POST", Some(secret)).await {
                Ok(secret) => secret,
                Err(Fault::Status(409)) => request("GET", None).await.map_err(fault)?,
                Err(error) => return Err(fault(error)),
            }
        }
        Err(error) => return Err(fault(error)),
    };
    KEYS.iter()
        .map(|key| {
            secret["data"][key]
                .as_str()
                .and_then(|value| STANDARD.decode(value).ok())
                .and_then(|value| String::from_utf8(value).ok())
                .filter(|value| !value.is_empty() && !value.contains('\0'))
        })
        .collect::<Option<Vec<_>>>()
        .ok_or_else(|| {
            "Installation Secret is incomplete or invalid; original keys were not changed.".into()
        })
}

/// The Secret through the API of the cluster the pod runs in, with the init container's own token.
async fn bootstrap(name: &str, state: &Path) -> Result<(), String> {
    let variable = |name: &str| std::env::var(name).map_err(|_| format!("{name} is required."));
    let namespace = variable("POD_NAMESPACE")?;
    let mut host = variable("KUBERNETES_SERVICE_HOST")?;
    if host.contains(':') {
        host = format!("[{host}]");
    }
    let port = std::env::var("KUBERNETES_SERVICE_PORT_HTTPS").unwrap_or_else(|_| "443".into());
    let secrets = format!(
        "https://{host}:{port}/api/v1/namespaces/{}/secrets",
        utf8_percent_encode(&namespace, SEGMENT)
    );
    let secret = format!("{secrets}/{}", utf8_percent_encode(name, SEGMENT));
    let authority = std::fs::read(Path::new(API).join("ca.crt"))
        .ok()
        .and_then(|pem| reqwest::Certificate::from_pem_bundle(&pem).ok())
        .ok_or("The cluster's certificate authority is unavailable.")?;
    let client = reqwest::Client::builder()
        .no_proxy()
        .tls_certs_only(authority)
        .timeout(Duration::from_secs(15))
        .build()
        .map_err(|error| error.to_string())?;
    let request = async |method: &'static str, body: Option<Value>| -> Result<Value, Fault> {
        // A projected token is renewed; read it for every request.
        let token = std::fs::read_to_string(Path::new(API).join("token"))
            .map_err(|_| Fault::Failed("The Kubernetes API token is unavailable.".into()))?;
        let builder = if method == "GET" {
            client.get(&secret)
        } else {
            client
                .post(&secrets)
                .body(body.map(|body| body.to_string()).unwrap_or_default())
        };
        let response = builder
            .bearer_auth(token.trim())
            .header(reqwest::header::CONTENT_TYPE, "application/json")
            .send()
            .await
            .map_err(|error| {
                Fault::Failed(format!("The Kubernetes API is unreachable: {error}"))
            })?;
        if !response.status().is_success() {
            return Err(Fault::Status(response.status().as_u16()));
        }
        let body = response.bytes().await.map_err(|error| {
            Fault::Failed(format!("The Kubernetes API answer broke off: {error}"))
        })?;
        serde_json::from_slice(&body)
            .map_err(|_| Fault::Failed("The Kubernetes API answered no JSON.".into()))
    };
    let initialized = ["data", "keys"].iter().any(|folder| {
        std::fs::read_dir(state.join(folder)).is_ok_and(|mut entries| entries.next().is_some())
    });
    ensure(request, name, &namespace, initialized).await?;
    let keys = state.join("keys");
    folder(&keys)?;
    std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .mode(0o600)
        .open(keys.join(".credentials-initialized"))
        .and_then(|marker| marker.set_modified(SystemTime::now()))
        .map_err(|error| error.to_string())?;
    println!("Installation keys ready");
    Ok(())
}

/// A folder of mode 0700 unless it exists.
fn folder(path: &Path) -> Result<(), String> {
    match std::fs::DirBuilder::new().mode(0o700).create(path) {
        Err(error) if error.kind() != std::io::ErrorKind::AlreadyExists || !path.is_dir() => {
            Err(format!("{}: {error}", path.display()))
        }
        _ => Ok(()),
    }
}

/// The app's data and key folders, and the private scratch folder on its own memory volume.
fn prepare(state: &Path, scratch: &Path) -> Result<(), String> {
    folder(&state.join("data"))?;
    folder(&state.join("keys"))?;
    // Decrypted working copies stay in memory, on their own device, readable only by the app.
    let private = scratch.join("private");
    folder(&private)?;
    let shared = std::fs::symlink_metadata(&private)
        .map_err(|error| error.to_string())?
        .file_type()
        .is_symlink()
        || std::fs::metadata(&private).map_or(true, |info| info.mode() & 0o077 != 0);
    if shared {
        return Err("Ungültiger Arbeitsbereich.".into());
    }
    Ok(())
}

/// Until the database host accepts TCP connections.
async fn wait(database: &str) -> Result<(), String> {
    let url = reqwest::Url::parse(database).map_err(|_| "Invalid LUMEN_DATABASE_URL.")?;
    let host = url
        .host_str()
        .filter(|host| !host.is_empty())
        .ok_or("Invalid LUMEN_DATABASE_URL.")?
        .trim_start_matches('[')
        .trim_end_matches(']')
        .to_owned();
    let port = url.port().unwrap_or(5432);
    println!("Waiting for PostgreSQL");
    loop {
        let connect = tokio::net::TcpStream::connect((host.as_str(), port));
        if let Ok(Ok(_)) = tokio::time::timeout(Duration::from_secs(3), connect).await {
            break;
        }
        tokio::time::sleep(Duration::from_secs(2)).await;
    }
    println!("App directories prepared; the database accepts connections");
    Ok(())
}

pub async fn run() -> i32 {
    rustix::process::umask(rustix::fs::Mode::from_raw_mode(0o077));
    let state = Path::new("/state");
    let outcome = async {
        if let Ok(name) = std::env::var("LUMEN_BOOTSTRAP_SECRET")
            && !name.is_empty()
        {
            bootstrap(&name, state).await?;
        }
        prepare(state, Path::new("/compose-scratch"))?;
        wait(&std::env::var("LUMEN_DATABASE_URL").map_err(|_| "LUMEN_DATABASE_URL is required.")?)
            .await
    }
    .await;
    match outcome {
        Ok(()) => 0,
        Err(message) => {
            eprintln!("{message}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    /// A Kubernetes namespace with at most the one Secret.
    struct Store(Mutex<Option<Value>>);

    impl Store {
        fn new(value: Option<Value>) -> Self {
            Self(Mutex::new(value))
        }

        fn answer(&self, method: &str, body: Option<Value>) -> Result<Value, Fault> {
            let mut value = self.0.lock().expect("store");
            match (method, value.as_ref()) {
                ("GET", None) => Err(Fault::Status(404)),
                ("GET", Some(secret)) => Ok(secret.clone()),
                (_, Some(_)) => Err(Fault::Status(409)),
                (_, None) => {
                    *value = body.clone();
                    Ok(body.expect("body"))
                }
            }
        }

        fn value(&self) -> Option<Value> {
            self.0.lock().expect("store").clone()
        }
    }

    async fn ensured(store: &Store, initialized: bool) -> Result<Vec<String>, String> {
        ensure(
            async |method, body| store.answer(method, body),
            "lumen-secret",
            "lumen",
            initialized,
        )
        .await
    }

    #[tokio::test]
    async fn first_install_generates_distinct_private_keys_and_reuses_them() {
        let store = Store::new(None);
        let first = ensured(&store, false).await.expect("created");
        assert_eq!(first.len(), 3);
        assert!(first.iter().all(|value| value.len() >= 48));
        assert!(first[0] != first[1] && first[1] != first[2] && first[0] != first[2]);
        let created = store.value().expect("secret");
        assert_eq!(
            created["metadata"]["annotations"]["helm.sh/resource-policy"],
            "keep"
        );
        assert_eq!(ensured(&store, true).await.expect("again"), first);
        assert_eq!(store.value(), Some(created));
    }

    #[tokio::test]
    async fn existing_installation_without_keys_is_not_reinitialized() {
        let store = Store::new(None);
        assert!(
            ensured(&store, true)
                .await
                .expect_err("refused")
                .contains("existing data")
        );
        assert_eq!(store.value(), None);
    }

    #[tokio::test]
    async fn incomplete_existing_secret_is_preserved_and_rejected() {
        let original = json!({"data":{"LUMEN_SECRET_KEY":STANDARD.encode("keep-me")}});
        let store = Store::new(Some(original.clone()));
        assert!(
            ensured(&store, false)
                .await
                .expect_err("refused")
                .contains("incomplete")
        );
        assert_eq!(store.value(), Some(original));
    }

    #[tokio::test]
    async fn concurrent_creator_does_not_replace_winning_keys() {
        let store = Store::new(None);
        let racing = async |method: &'static str, body: Option<Value>| {
            if method == "POST" {
                let mut other = body.clone().expect("body");
                for key in KEYS {
                    other["data"][key] = json!(STANDARD.encode("other-installation-key"));
                }
                *store.0.lock().expect("store") = Some(other);
            }
            store.answer(method, body)
        };
        let actual = ensure(racing, "lumen-secret", "lumen", false)
            .await
            .expect("winner");
        assert_eq!(actual, ["other-installation-key"; 3]);
    }

    #[tokio::test]
    async fn invalid_secret_values_are_rejected_without_replacement() {
        for value in [
            "invalid-base64!".to_owned(),
            STANDARD.encode(""),
            STANDARD.encode("null\0byte"),
        ] {
            let data = KEYS
                .iter()
                .map(|key| (key.to_string(), json!(value)))
                .collect::<Map<_, _>>();
            let original = json!({ "data": data });
            let store = Store::new(Some(original.clone()));
            assert!(
                ensured(&store, false)
                    .await
                    .expect_err(&value)
                    .contains("invalid")
            );
            assert_eq!(store.value(), Some(original));
        }
    }

    #[tokio::test]
    async fn other_api_failures_stop_the_initialization() {
        let failed = ensure(
            async |_, _| Err(Fault::Status(403)),
            "lumen-secret",
            "lumen",
            false,
        )
        .await;
        assert_eq!(
            failed.expect_err("forbidden"),
            "The Kubernetes API answered HTTP 403."
        );
    }

    #[test]
    fn folders_are_private_and_a_foreign_scratch_folder_is_refused() {
        use std::os::unix::fs::PermissionsExt;
        let root = tempfile::tempdir().expect("root");
        let (state, scratch) = (root.path().join("state"), root.path().join("scratch"));
        std::fs::create_dir_all(&state).expect("state");
        std::fs::create_dir_all(&scratch).expect("scratch");
        prepare(&state, &scratch).expect("prepared");
        for path in [
            state.join("data"),
            state.join("keys"),
            scratch.join("private"),
        ] {
            assert_eq!(
                std::fs::metadata(path).expect("folder").mode() & 0o777,
                0o700
            );
        }
        prepare(&state, &scratch).expect("again");
        std::fs::set_permissions(scratch.join("private"), PermissionsExt::from_mode(0o750))
            .expect("mode");
        assert_eq!(
            prepare(&state, &scratch),
            Err("Ungültiger Arbeitsbereich.".into())
        );
        std::fs::remove_dir(scratch.join("private")).expect("remove");
        std::os::unix::fs::symlink(&state, scratch.join("private")).expect("link");
        assert_eq!(
            prepare(&state, &scratch),
            Err("Ungültiger Arbeitsbereich.".into())
        );
        assert_eq!(token().expect("token").len(), 64);
    }
}
