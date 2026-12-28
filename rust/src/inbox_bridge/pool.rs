//! Capacity is supplied by the operator, ownership only by the authenticated
//! request. No address, hostname, cluster credential or key comes from the UI.
use super::*;
use crate::held::Watched as _;
use std::os::unix::fs::PermissionsExt;
use std::{fs, path::PathBuf, time::Duration};

#[derive(Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub(crate) struct Slot {
    pub(super) id: Uuid,
    mail: String,
    dav: String,
    ca: String,
    client: String,
}
fn root() -> PathBuf {
    PathBuf::from(std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()))
        .join("inbox-bridges")
}
fn read(name: &str) -> Result<Option<Vec<u8>>, ApiError> {
    let path = root().join(name);
    match fs::symlink_metadata(&path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Ok(meta) if meta.is_file() && meta.permissions().mode() & 0o077 == 0 => {
            fs::read(path).map(Some).map_err(|_| UNAVAILABLE)
        }
        _ => Err(UNAVAILABLE),
    }
}
fn inventory() -> Result<Vec<Slot>, ApiError> {
    let Some(raw) = read("pool.json")? else {
        return Ok(Vec::new());
    };
    let rows: Vec<Slot> = serde_json::from_slice(&raw).map_err(|_| UNAVAILABLE)?;
    validate_inventory(&rows)?;
    Ok(rows)
}
fn validate_inventory(rows: &[Slot]) -> Result<(), ApiError> {
    let mut ids = BTreeSet::new();
    let mut hosts = BTreeSet::new();
    let mut issuers = BTreeSet::new();
    for row in rows {
        if row.id.is_nil()
            || !ids.insert(row.id)
            || !issuers.insert(row.ca.trim())
            || [&row.mail, &row.dav].iter().any(|h| {
                h.is_empty()
                    || h.len() > 253
                    || !h
                        .bytes()
                        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b".-".contains(&b))
                    || !hosts.insert(*h)
            })
        {
            return Err(UNAVAILABLE);
        }
    }
    Ok(())
}
pub(super) fn get(id: Uuid) -> Result<Slot, ApiError> {
    inventory()?
        .into_iter()
        .find(|s| s.id == id)
        .ok_or(UNAVAILABLE)
}
pub(crate) fn host(name: &str) -> Result<Option<Slot>, ApiError> {
    Ok(inventory()?
        .into_iter()
        .find(|s| name == s.mail || name == s.dav))
}
pub(crate) fn manual(target: &Value) -> Result<(), ApiError> {
    if host(target["host"].as_str().ok_or_else(invalid)?)?.is_some() {
        return Err(MANAGED);
    }
    Ok(())
}
impl Slot {
    pub(crate) fn tls(&self) -> Result<rustls::ClientConfig, ApiError> {
        use rustls::pki_types::{CertificateDer, PrivateKeyDer, pem::PemObject};
        let mut roots = rustls::RootCertStore::empty();
        roots
            .add(CertificateDer::from_pem_slice(self.ca.as_bytes()).map_err(|_| UNAVAILABLE)?)
            .map_err(|_| UNAVAILABLE)?;
        let cert =
            CertificateDer::from_pem_slice(self.client.as_bytes()).map_err(|_| UNAVAILABLE)?;
        let key = PrivateKeyDer::from_pem_slice(self.client.as_bytes()).map_err(|_| UNAVAILABLE)?;
        rustls::ClientConfig::builder_with_provider(std::sync::Arc::new(
            rustls::crypto::ring::default_provider(),
        ))
        .with_safe_default_protocol_versions()
        .map_err(|_| UNAVAILABLE)?
        .with_root_certificates(roots)
        .with_client_auth_cert(vec![cert], key)
        .map_err(|_| UNAVAILABLE)
    }
    pub(crate) fn client(
        &self,
        b: reqwest::ClientBuilder,
    ) -> Result<reqwest::ClientBuilder, ApiError> {
        Ok(b.tls_certs_only([
            reqwest::Certificate::from_pem(self.ca.as_bytes()).map_err(|_| UNAVAILABLE)?
        ])
        .identity(reqwest::Identity::from_pem(self.client.as_bytes()).map_err(|_| UNAVAILABLE)?))
    }
    pub(super) fn request(
        &self,
        owner: Uuid,
        service: &str,
        path: &str,
        method: Method,
    ) -> Result<reqwest::RequestBuilder, ApiError> {
        let host = match service {
            "mail" => &self.mail,
            "dav" => &self.dav,
            _ => return Err(invalid()),
        };
        let http = self
            .client(reqwest::Client::builder())?
            .no_proxy()
            .http1_only()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .connect_timeout(Duration::from_secs(4))
            .timeout(Duration::from_secs(12))
            .build()
            .map_err(|_| UNAVAILABLE)?;
        Ok(http
            .request(method, format!("https://{host}:8443/{path}"))
            .header("x-lumen-owner", owner.to_string()))
    }
    pub(super) async fn identity(&self, owner: Uuid, service: &str) -> Result<Value, ApiError> {
        let resp = self
            .request(owner, service, "identity", Method::POST)?
            .watched()
            .send()
            .await
            .map_err(|_| UNAVAILABLE)?;
        if !resp.status().is_success() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte genau ein Proton-Konto in der Bridge anmelden und den gemeinsamen Adressmodus verwenden.",
            ));
        }
        let result: Value = serde_json::from_slice(&resp.bytes().await.map_err(|_| UNAVAILABLE)?)
            .map_err(|_| UNAVAILABLE)?;
        if result.is_null() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Anmeldung ist noch offen. Melde dich im Anmeldefenster an und prüfe die Verbindung erneut.",
            ));
        }
        Ok(result)
    }
    fn targets(&self, p: &Profile) -> [(Uuid, &str, i32, &'static str); 3] {
        [
            (p.imap_target, &self.mail, 9930, "imap"),
            (p.smtp_target, &self.mail, 4650, "smtp"),
            (p.dav_target, &self.dav, 8444, "caldav"),
        ]
    }
    pub(super) fn check(&self, p: &Profile, ends: &Targets) -> Result<(), ApiError> {
        for ((_, host, port, protocol), v) in self
            .targets(p)
            .into_iter()
            .zip([&ends.imap, &ends.smtp, &ends.dav])
        {
            if v["host"] != host
                || v["port"] != port
                || v["protocol"] != protocol
                || v["tls"] != "ssl"
            {
                return Err(UNAVAILABLE);
            }
        }
        Ok(())
    }
}
pub(super) fn profiles() -> Result<Vec<Profile>, ApiError> {
    load_profiles("assignments")
}
fn load_profiles(name: &str) -> Result<Vec<Profile>, ApiError> {
    let Some(raw) = read(name)? else {
        return Ok(vec![]);
    };
    let data = crate::service_config::decrypt(std::str::from_utf8(&raw).map_err(|_| UNAVAILABLE)?)?;
    let values: Vec<Profile> = serde_json::from_value(data).map_err(|_| UNAVAILABLE)?;
    let mut ids = BTreeSet::new();
    let mut owners = BTreeSet::new();
    for v in &values {
        if !v.address.is_empty() {
            v.validate()?;
        } else if !v.senders.is_empty() {
            return Err(UNAVAILABLE);
        }
        if v.owner.is_nil() || !ids.insert(v.id) || !owners.insert(v.owner) {
            return Err(UNAVAILABLE);
        }
    }
    Ok(values)
}
fn save_profiles(name: &str, rows: &[Profile]) -> Result<(), ApiError> {
    let token = crate::service_config::encrypt(&json!(rows))?;
    crate::service_config::decrypt(&token)?;
    persist(name, token.as_bytes())
}
fn persist(name: &str, bytes: &[u8]) -> Result<(), ApiError> {
    use std::io::Write;
    let dir = root();

    let mut tmp = tempfile::NamedTempFile::new_in(&dir).map_err(|_| UNAVAILABLE)?;
    tmp.write_all(bytes).map_err(|_| UNAVAILABLE)?;
    tmp.as_file().sync_all().map_err(|_| UNAVAILABLE)?;
    tmp.persist(dir.join(name)).map_err(|_| UNAVAILABLE)?;
    fs::File::open(dir)
        .and_then(|d| d.sync_all())
        .map_err(|_| UNAVAILABLE)
}
const LOCK: &str = "SELECT pg_advisory_xact_lock(hashtextextended('inbox:bridge-installations',0))";
pub(super) async fn lock(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    sqlx::query(LOCK).execute(tx.connection()).await?;
    Ok(())
}
// A reservation is not a profile. Old readers still see only completed bindings.
// Keep target IDs across a restart, even if SQL committed just before publication.
fn reservations() -> Result<Vec<Profile>, ApiError> {
    let pending = load_profiles("reservations")?;
    if pending.iter().any(|p| !p.address.is_empty()) {
        return Err(UNAVAILABLE);
    }
    Ok(pending)
}
fn fresh(owner: Uuid, id: Uuid) -> Result<Profile, ApiError> {
    let base = format!(
        "{}/api/inbox/bridges/session/{id}",
        std::env::var("LUMEN_ORIGIN")
            .map_err(|_| UNAVAILABLE)?
            .trim_end_matches('/')
    );
    if !base.starts_with("https://") {
        return Err(UNAVAILABLE);
    }
    let p = Profile {
        owner,
        id,
        address: String::new(),
        senders: Vec::new(),
        imap_target: Uuid::new_v4(),
        smtp_target: Uuid::new_v4(),
        dav_target: Uuid::new_v4(),
        calendar_path: calendar_root(),
        contacts_path: contacts_root(),
        mail_login: format!("{base}/mail/"),
        dav_login: format!("{base}/dav/"),
    };
    Ok(p)
}
fn operator_ready() -> Result<bool, ApiError> {
    Ok(read("operator")?
        .and_then(|v| serde_json::from_slice::<i64>(&v).ok())
        .is_some_and(|until| until > jiff::Timestamp::now().as_second()))
}
fn blocked(id: Uuid) -> Result<bool, ApiError> {
    Ok(read(&format!("blocked-{id}"))?.is_some())
}

async fn authorized(db: &Database, headers: &HeaderMap) -> Result<RequestTransaction, ApiError> {
    let mut tx = calendar_shared::begin(db, headers, &Method::POST).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    crate::task_approvals::needs_key(&mut tx).await?;
    lock(&mut tx).await?;
    Ok(tx)
}
pub(crate) async fn prepare(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = crate::notes::input(
        &db,
        request,
        1024,
        Some(crate::access::Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    if body != json!({}) {
        return Err(invalid());
    }
    let address = db.request_address(&headers).await?;
    let mut tx = authorized(&db, &headers).await?;
    let owner = tx.session.id;
    let rows = profiles()?;
    let mut orders = reservations()?;
    let slots = inventory()?;
    let known = rows.iter().find(|p| p.owner == owner);
    let p = if let Some(old) = known {
        old.clone()
    } else if let Some(p) = orders.iter().find(|p| p.owner == owner) {
        p.clone()
    } else {
        let free = slots
            .iter()
            .find(|s| rows.iter().chain(&orders).all(|p| p.id != s.id));
        let id = match free {
            Some(s) => s.id,
            None if operator_ready()? => Uuid::new_v4(),
            None => return Err(NO_CAPACITY),
        };
        let p = fresh(owner, id)?;
        orders.push(p.clone());
        save_profiles("reservations", &orders)?;
        p
    };
    if rows
        .iter()
        .chain(&orders)
        .any(|q| q.id == p.id && q.owner != owner)
    {
        return Err(UNAVAILABLE);
    }
    let Some(slot) = slots.iter().find(|s| s.id == p.id) else {
        if known.is_some() {
            return Err(UNAVAILABLE);
        }
        if blocked(p.id)? || !operator_ready()? {
            return Err(NO_CAPACITY);
        }
        tx.commit().await?;
        return Ok(Json(json!({"provisioning":true})));
    };
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    for (tid, host, port, protocol) in slot.targets(&p) {
        sqlx::query("INSERT INTO mail_targets(id,host,port,protocol,tls) VALUES($1,$2,$3,$4,'ssl') ON CONFLICT DO NOTHING")
          .bind(tid).bind(host).bind(port).bind(protocol).execute(tx.connection()).await?;
    }
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    targets(&mut tx, &p).await?;
    tx.commit().await?;
    if known.is_some() {
        return Ok(Json(p.public(db.origin(), &address)));
    }
    // The operator cannot authenticate on behalf of a person. Publish only
    // from their authorized request and only after the targets are durable.
    let mut tx = authorized(&db, &headers).await?;
    if tx.session.id != owner {
        return Err(UNAVAILABLE);
    }
    let mut rows = profiles()?;
    if let Some(saved) = rows.iter().find(|v| v.matches(owner, p.id)) {
        return Ok(Json(saved.public(db.origin(), &address)));
    }
    let mut orders = reservations()?;
    if !orders.contains(&p) || rows.iter().any(|v| v.owner == owner || v.id == p.id) {
        return Err(UNAVAILABLE);
    }
    targets(&mut tx, &p).await?;
    rows.push(p.clone());
    save_profiles("assignments", &rows)?;
    orders.retain(|v| v.id != p.id);
    save_profiles("reservations", &orders)?;
    tx.commit().await?;
    Ok(Json(p.public(db.origin(), &address)))
}
const NO_CAPACITY: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Zurzeit ist auf diesem Server keine freie Proton-Verbindung verfügbar.",
);

mod provision;
pub(crate) use provision::command;
pub(super) fn confirm(p: &Profile, mut senders: Vec<String>) -> Result<Profile, ApiError> {
    if senders.is_empty() {
        return Err(UNAVAILABLE);
    }
    for addr in &mut senders {
        crate::inbox_identity::address(addr)?;
    }
    if !p.address.is_empty() && p.address != senders[0] {
        return Err(MANAGED);
    }
    let mut next = p.clone();
    next.address = senders[0].clone();
    next.senders = senders;
    next.validate()?;
    if next != *p {
        let mut rows = profiles()?;
        let saved = rows
            .iter_mut()
            .find(|v| v.matches(p.owner, p.id))
            .ok_or(UNAVAILABLE)?;
        if saved != p {
            return Err(UNAVAILABLE);
        }
        *saved = next.clone();
        save_profiles("assignments", &rows)?;
    }
    Ok(next)
}
