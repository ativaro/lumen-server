//! Private browser MCP sessions on explicitly granted external SSH hosts, and the ephemeral
//! mailboxes of authenticated, outbound-only Desktop connectors.
use super::{
    Failure, Outcome,
    stdio::Client,
    targets::{Registry, arguments},
};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, VecDeque},
    sync::{Arc, Condvar, Mutex},
    time::{Duration, Instant},
};
use uuid::Uuid;

fn value(detail: &str) -> Failure {
    Failure::value(detail)
}

fn uuid(text: &str) -> Outcome<String> {
    Uuid::parse_str(text)
        .map(|id| id.to_string())
        .map_err(|_| value("Ungültige Kennung."))
}

const SEEN: Duration = Duration::from_secs(90);

struct Peer {
    instance: String,
    grant: Value,
    title: Value,
    seen: Instant,
    queue: VecDeque<Value>,
    polling: bool,
}

struct Call {
    instance: String,
    claimed: bool,
    result: Option<Value>,
}

#[derive(Default)]
struct Mailboxes {
    /// (owner, device) -> the Desktop that currently polls for browser work.
    peers: HashMap<(String, String), Peer>,
    /// (owner, device, call) -> a request waiting for the Desktop's answer.
    calls: HashMap<(String, String, String), Call>,
}

#[derive(Default)]
pub(crate) struct Relay {
    state: Mutex<Mailboxes>,
    changed: Condvar,
}

impl Relay {
    /// Drop every Desktop of an owner whose grant is no longer the given one.
    pub(crate) fn grants(&self, owner: &str, grants: &Value) {
        let mut state = self.state.lock().expect("relay");
        state.peers.retain(|(user, device), peer| {
            user != owner || grants.get(device) == Some(&peer.grant)
        });
        self.changed.notify_all();
    }

    pub(crate) fn providers(&self, owner: &str) -> Map<String, Value> {
        self.state
            .lock()
            .expect("relay")
            .peers
            .iter()
            .filter(|((user, _), peer)| user == owner && peer.seen.elapsed() < SEEN)
            .map(|((_, device), peer)| {
                (
                    format!("desktop-{}", device.replace('-', "")),
                    json!({"title":peer.title,"desktop":device,"instance":peer.instance,"grant":peer.grant}),
                )
            })
            .collect()
    }

    fn peer<'a>(state: &'a mut Mailboxes, owner: &str, target: &Value) -> Outcome<&'a mut Peer> {
        let key = (
            owner.to_owned(),
            target["desktop"].as_str().unwrap_or_default().to_owned(),
        );
        state
            .peers
            .get_mut(&key)
            .filter(|peer| {
                target["instance"] == peer.instance.as_str()
                    && target["grant"] == peer.grant
                    && peer.seen.elapsed() < SEEN
            })
            .ok_or_else(|| {
                value("Der Desktop ist nicht mehr verbunden. Die Aktion wird nicht wiederholt.")
            })
    }

    /// The Desktop's long poll: the next browser command, `{"reset":true}` for a new connection, or null.
    pub(crate) fn poll(
        &self,
        owner: &str,
        device: &str,
        instance: &str,
        grant: &Value,
        title: &Value,
    ) -> Outcome<Value> {
        let key = (owner.to_owned(), device.to_owned());
        let mut state = self.state.lock().expect("relay");
        let known = state
            .peers
            .get(&key)
            .is_some_and(|peer| peer.instance == instance && peer.grant == *grant);
        if !known {
            if !state.peers.contains_key(&key) && state.peers.len() >= 200 {
                state.peers.retain(|_, peer| peer.seen.elapsed() < SEEN);
                if state.peers.len() >= 200 {
                    return Err(value("Zu viele Browserverbindungen."));
                }
            }
            state.peers.insert(
                key,
                Peer {
                    instance: instance.into(),
                    grant: grant.clone(),
                    title: title.clone(),
                    seen: Instant::now(),
                    queue: VecDeque::new(),
                    polling: false,
                },
            );
            self.changed.notify_all();
            return Ok(json!({"reset":true}));
        }
        let peer = state.peers.get_mut(&key).expect("peer");
        if peer.polling {
            return Err(value("Dieser Desktop wartet bereits auf Browseraufgaben."));
        }
        peer.seen = Instant::now();
        peer.polling = true;
        let end = Instant::now() + Duration::from_secs(15);
        let outcome =
            loop {
                let Some(peer) = state.peers.get_mut(&key).filter(|peer| {
                    peer.instance == instance && peer.grant == *grant && peer.polling
                }) else {
                    return Err(value("Die Desktop-Verbindung wurde ersetzt oder entzogen."));
                };
                if let Some(command) = peer.queue.pop_front() {
                    let call = command["id"].as_str().unwrap_or_default().to_owned();
                    if let Some(call) = state.calls.get_mut(&(key.0.clone(), key.1.clone(), call)) {
                        call.claimed = true;
                    }
                    break command;
                }
                let remaining = end.saturating_duration_since(Instant::now());
                if remaining.is_zero() {
                    break Value::Null;
                }
                state = self
                    .changed
                    .wait_timeout(state, remaining)
                    .expect("relay")
                    .0;
            };
        if let Some(peer) = state.peers.get_mut(&key) {
            peer.polling = false;
        }
        Ok(outcome)
    }

    /// The Desktop's answer to a command it claimed.
    pub(crate) fn reply(
        &self,
        owner: &str,
        device: &str,
        instance: &str,
        identity: &str,
        result: &Value,
    ) -> Outcome<()> {
        if super::python(result).len() > 4 * 1024 * 1024 {
            return Err(value("Die Browserantwort ist zu groß."));
        }
        let mut state = self.state.lock().expect("relay");
        let call = state
            .calls
            .get_mut(&(owner.into(), device.into(), identity.into()))
            .filter(|call| call.instance == instance && call.claimed)
            .ok_or_else(|| value("Diese Browserantwort ist nicht mehr angefordert."))?;
        if call.result.is_some() {
            return Err(value("Diese Browserantwort wurde bereits übergeben."));
        }
        call.result = Some(result.clone());
        self.changed.notify_all();
        Ok(())
    }

    /// Queue a command for a Desktop and wait up to 55 seconds for its answer.
    pub(crate) fn request(
        &self,
        owner: &str,
        target: &Value,
        session: &str,
        method: &str,
        params: &Value,
    ) -> Outcome<Value> {
        let mut state = self.state.lock().expect("relay");
        let identity = Uuid::new_v4().to_string();
        let instance = {
            let peer = Self::peer(&mut state, owner, target)?;
            peer.queue.push_back(
                json!({"id":identity,"session":session,"method":method,"params":params}),
            );
            peer.instance.clone()
        };
        let key = (
            owner.to_owned(),
            target["desktop"].as_str().unwrap_or_default().to_owned(),
            identity.clone(),
        );
        state.calls.insert(
            key.clone(),
            Call {
                instance,
                claimed: false,
                result: None,
            },
        );
        self.changed.notify_all();
        let end = Instant::now() + Duration::from_secs(55);
        let outcome = loop {
            if let Some(result) = state.calls.get(&key).and_then(|call| call.result.clone()) {
                break Self::peer(&mut state, owner, target).map(|_| result);
            }
            if let Err(error) = Self::peer(&mut state, owner, target) {
                break Err(error);
            }
            let remaining = end.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                break Err(value(
                    "Die Browserantwort fehlt. Ausgang unbekannt; nicht ungeprüft wiederholen.",
                ));
            }
            state = self
                .changed
                .wait_timeout(state, remaining.min(Duration::from_secs(2)))
                .expect("relay")
                .0;
        };
        state.calls.remove(&key);
        if let Some(peer) = state.peers.get_mut(&(key.0, key.1)) {
            peer.queue.retain(|item| item["id"] != identity.as_str());
        }
        let result = outcome?;
        match result.as_object() {
            Some(fields) if fields.len() == 1 && result["value"].is_object() => {
                Ok(result["value"].clone())
            }
            _ => Err(value(
                "Der Desktop konnte die Browseraktion nicht abschließen.",
            )),
        }
    }
}

enum Transport {
    Ssh(Mutex<Client>),
    Desktop { target: Value },
}

struct Changing {
    paused: bool,
    revision: i64,
    touched: Instant,
    /// call id -> the digest of its parameters and what is known about its outcome.
    calls: HashMap<String, (String, &'static str)>,
}

struct Session {
    transport: Transport,
    context: String,
    target: String,
    title: Value,
    configuration: Value,
    tools: Value,
    changing: Mutex<Changing>,
    /// One browser action at a time.
    busy: Mutex<()>,
}

type Key = (String, String);

#[derive(Default)]
struct Open {
    items: HashMap<Key, Arc<Session>>,
    starting: HashMap<Key, u64>,
    claims: u64,
    watching: bool,
}

pub(crate) struct Sessions {
    registry: Arc<Registry>,
    pub(crate) relay: Relay,
    open: Mutex<Open>,
}

fn public(identity: &str, session: &Session) -> Value {
    let changing = session.changing.lock().expect("browser state");
    json!({"id":identity,"context":session.context,"target":session.target,"title":session.title,
        "paused":changing.paused,"revision":changing.revision})
}

impl Sessions {
    pub(crate) fn new(registry: Arc<Registry>) -> Arc<Self> {
        Arc::new(Self {
            registry,
            relay: Relay::default(),
            open: Mutex::default(),
        })
    }

    /// Connected Desktops and the SSH targets of this owner that offer a browser program.
    fn providers(&self, owner: &str) -> Outcome<Map<String, Value>> {
        let mut result = self.relay.providers(owner);
        for (key, target) in self.registry.targets(owner)? {
            if target
                .get("browser")
                .is_some_and(|browser| !browser.is_null())
            {
                result.insert(key, target);
            }
        }
        Ok(result)
    }

    fn send(
        &self,
        owner: &str,
        identity: &str,
        session: &Session,
        method: &str,
        params: &Value,
    ) -> Outcome<Value> {
        match &session.transport {
            Transport::Ssh(client) => client.lock().expect("browser client").send(method, params),
            Transport::Desktop { target } => {
                self.relay.request(owner, target, identity, method, params)
            }
        }
    }

    pub(crate) fn listing(&self, owner: &str, context: &str) -> Outcome<Value> {
        let (owner, context) = (uuid(owner)?, uuid(context)?);
        let items = self
            .open
            .lock()
            .expect("browsers")
            .items
            .iter()
            .filter(|((user, _), session)| *user == owner && session.context == context)
            .map(|((_, identity), session)| public(identity, session))
            .collect::<Vec<_>>();
        let providers = self
            .providers(&owner)?
            .iter()
            .map(|(key, target)| {
                let kind = if target.get("desktop").is_some_and(|d| !d.is_null()) {
                    "desktop"
                } else {
                    "ssh"
                };
                json!({"id":key,"title":target["title"],"kind":kind})
            })
            .collect::<Vec<_>>();
        Ok(json!({"items":items,"providers":providers}))
    }

    /// The session, if it still belongs to this context, its machine is unchanged and it is not expired.
    fn current(&self, owner: &str, identity: &str, context: &str) -> Outcome<Arc<Session>> {
        let key = (uuid(owner)?, uuid(identity)?);
        let session = self
            .open
            .lock()
            .expect("browsers")
            .items
            .get(&key)
            .filter(|session| uuid(context).is_ok_and(|context| context == session.context))
            .cloned()
            .ok_or_else(|| value("Diese Browsersitzung ist nicht verfügbar."))?;
        if self.providers(&key.0)?.get(&session.target) != Some(&session.configuration) {
            return Err(value(
                "Der Browserrechner wurde geändert oder ist nicht mehr freigegeben.",
            ));
        }
        if session
            .changing
            .lock()
            .expect("browser state")
            .touched
            .elapsed()
            > Duration::from_secs(1200)
        {
            return Err(value(
                "Die Browsersitzung ist abgelaufen. Bitte neu starten.",
            ));
        }
        Ok(session)
    }

    /// Check a session without handing it out, e.g. before closing or changing it.
    pub(crate) fn check(&self, owner: &str, identity: &str, context: &str) -> Outcome<()> {
        self.current(owner, identity, context).map(drop)
    }

    pub(crate) fn start(
        self: &Arc<Self>,
        owner: &str,
        identity: &str,
        context: &str,
        target_id: &str,
    ) -> Outcome<Value> {
        let (owner, identity, context) = (uuid(owner)?, uuid(identity)?, uuid(context)?);
        let key = (owner.clone(), identity.clone());
        if self.open.lock().expect("browsers").items.contains_key(&key) {
            let session = self.current(&owner, &identity, &context)?;
            if session.target != target_id {
                return Err(value(
                    "Diese Browseranfrage gehört bereits zu einem anderen Rechner.",
                ));
            }
            return Ok(public(&identity, &session));
        }
        let target = self
            .providers(&owner)?
            .remove(target_id)
            .ok_or_else(|| value("Bitte zuerst einen Browserrechner freigeben."))?;
        let claim = {
            let mut open = self.open.lock().expect("browsers");
            if open.starting.contains_key(&key) {
                return Err(value("Diese Browsersitzung startet bereits."));
            }
            let active = open.items.keys().chain(open.starting.keys());
            let (all, own) = active.fold((0, 0), |(all, own), (user, _)| {
                (all + 1, own + usize::from(*user == owner))
            });
            if all >= 12 || own >= 3 {
                return Err(value(
                    "Bitte zuerst eine bestehende Browsersitzung beenden.",
                ));
            }
            open.claims += 1;
            let claim = open.claims;
            open.starting.insert(key.clone(), claim);
            claim
        };
        let started = (|| -> Outcome<Value> {
            let desktop = target.get("desktop").is_some_and(|d| !d.is_null());
            let transport = if desktop {
                self.relay
                    .request(&owner, &target, &identity, "start", &json!({}))?;
                Transport::Desktop {
                    target: target.clone(),
                }
            } else {
                let words = target["browser"]["command"]
                    .as_array()
                    .map(|words| words.iter().filter_map(Value::as_str).collect::<Vec<_>>())
                    .unwrap_or_default();
                let mut args = arguments(&target);
                args.push(super::join(&words));
                Transport::Ssh(Mutex::new(Client::connect(&args)?))
            };
            let session = Session {
                transport,
                context: context.clone(),
                target: target_id.to_owned(),
                title: target["title"].clone(),
                configuration: target.clone(),
                tools: Value::Null,
                changing: Mutex::new(Changing {
                    paused: false,
                    revision: 1,
                    touched: Instant::now(),
                    calls: HashMap::new(),
                }),
                busy: Mutex::default(),
            };
            let checked = (|| -> Outcome<Value> {
                let tools =
                    self.send(&owner, &identity, &session, "tools/list", &json!({}))?["tools"]
                        .clone();
                let names = tools
                    .as_array()
                    .map(|tools| {
                        tools
                            .iter()
                            .filter_map(|tool| tool["name"].as_str())
                            .collect::<Vec<_>>()
                    })
                    .unwrap_or_default();
                let complete = [
                    "browser_navigate",
                    "browser_snapshot",
                    "browser_take_screenshot",
                    "browser_tabs",
                ]
                .iter()
                .all(|name| names.contains(name));
                if !complete {
                    return Err(value(
                        "Dieser Dienst bietet keine vollständigen Browserwerkzeuge an.",
                    ));
                }
                if self.providers(&owner)?.get(target_id) != Some(&target) {
                    return Err(value(
                        "Die Browserfreigabe wurde während des Starts geändert.",
                    ));
                }
                Ok(tools)
            })();
            let tools = match checked {
                Ok(tools) => tools,
                Err(error) => {
                    self.end(&owner, &identity, &session);
                    return Err(error);
                }
            };
            let session = Arc::new(Session { tools, ..session });
            let mut open = self.open.lock().expect("browsers");
            if open.starting.get(&key) != Some(&claim) {
                drop(open);
                self.end(&owner, &identity, &session);
                return Err(value(
                    "Die Browserfreigabe wurde während des Starts geändert.",
                ));
            }
            open.items.insert(key.clone(), session.clone());
            if !open.watching {
                open.watching = true;
                let sessions = self.clone();
                std::thread::spawn(move || sessions.watch());
            }
            Ok(public(&identity, &session))
        })();
        let mut open = self.open.lock().expect("browsers");
        if open.starting.get(&key) == Some(&claim) {
            open.starting.remove(&key);
        }
        started
    }

    /// Closing a Desktop session is best effort; the Desktop also expires sessions independently.
    fn end(&self, owner: &str, identity: &str, session: &Session) {
        if let Transport::Desktop { target } = &session.transport {
            let _ = self
                .relay
                .request(owner, target, identity, "close", &json!({}));
        }
    }

    /// Hand the browser to the user (`paused`) or back to Lumen.
    pub(crate) fn change(
        &self,
        owner: &str,
        identity: &str,
        context: &str,
        revision: &Value,
        paused: &Value,
    ) -> Outcome<Value> {
        let session = self.current(owner, identity, context)?;
        // Mark the takeover at once; an action that is already running may still finish.
        let mut changing = session.changing.lock().expect("browser state");
        if changing.revision != revision.as_i64().unwrap_or(-1) {
            return Err(value("Die Browsersteuerung wurde inzwischen geändert."));
        }
        changing.paused = paused.as_bool().unwrap_or(false);
        changing.revision += 1;
        changing.touched = Instant::now();
        drop(changing);
        Ok(public(&uuid(identity)?, &session))
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn call(
        &self,
        owner: &str,
        identity: &str,
        context: &str,
        method: &str,
        params: &Value,
        human: bool,
        call_id: Option<&str>,
    ) -> Outcome<Value> {
        let session = self.current(owner, identity, context)?;
        let _busy = session.busy.lock().expect("browser action");
        let ended = || value("Diese Browsersitzung wurde beendet.");
        if !Arc::ptr_eq(&self.current(owner, identity, context)?, &session) {
            return Err(ended());
        }
        if method == "tools/list" {
            return Ok(json!({"tools":session.tools}));
        }
        let name = params["name"].as_str().unwrap_or_default();
        let known = session
            .tools
            .as_array()
            .is_some_and(|tools| tools.iter().any(|tool| tool["name"] == name));
        if method != "tools/call" || !known {
            return Err(value("Dieses Browserwerkzeug ist nicht verfügbar."));
        }
        let readonly = matches!(name, "browser_snapshot" | "browser_take_screenshot")
            || name == "browser_tabs" && params["arguments"]["action"] == "list";
        let key = call_id.map(uuid).transpose()?;
        let digest = Sha256::digest(super::python(params))
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>();
        {
            let mut changing = session.changing.lock().expect("browser state");
            if !human && changing.paused {
                return Err(value(
                    "Der Browser ist von dir übernommen. Lumen wartet auf die Rückgabe.",
                ));
            }
            if human && !changing.paused && !readonly {
                return Err(value("Bitte zuerst den Browser übernehmen."));
            }
            if super::python(params).len() > 65536 {
                return Err(value("Die Browseraktion ist zu groß."));
            }
            if let Some(key) = &key {
                if let Some((old, state)) = changing.calls.get(key) {
                    if *old != digest {
                        return Err(value(
                            "Eine wiederholte Browseraktion enthält andere Angaben.",
                        ));
                    }
                    return Ok(
                        json!({"isError":true,"content":[{"type":"text","text":format!("{state} Erst den aktuellen Browserzustand prüfen; die Aktion wird nicht wiederholt.")}]}),
                    );
                }
                if changing.calls.len() >= 2048 {
                    return Err(value(
                        "Die Browsersitzung hat ihre Aktionsgrenze erreicht. Bitte neu starten.",
                    ));
                }
                changing.calls.insert(
                    key.clone(),
                    (digest.clone(), "Ausgang der Browseraktion unbekannt."),
                );
            }
        }
        let result = self.send(&uuid(owner)?, &uuid(identity)?, &session, method, params)?;
        if !Arc::ptr_eq(&self.current(owner, identity, context)?, &session) {
            return Err(ended());
        }
        let mut changing = session.changing.lock().expect("browser state");
        if !human || !readonly {
            changing.touched = Instant::now();
        }
        if let Some(key) = key {
            changing.calls.insert(
                key,
                (digest, "Diese Browseraktion wurde bereits ausgeführt."),
            );
        }
        Ok(result)
    }

    pub(crate) fn close(&self, owner: &str, identity: &str) -> Outcome<()> {
        let key = (uuid(owner)?, uuid(identity)?);
        let session = {
            let mut open = self.open.lock().expect("browsers");
            open.starting.remove(&key);
            open.items.remove(&key)
        };
        if let Some(session) = session {
            self.end(&key.0, &key.1, &session);
        }
        Ok(())
    }

    fn watch(&self) {
        loop {
            std::thread::sleep(Duration::from_secs(2));
            let items = self
                .open
                .lock()
                .expect("browsers")
                .items
                .iter()
                .map(|(key, session)| (key.clone(), session.context.clone()))
                .collect::<Vec<_>>();
            for ((owner, identity), context) in items {
                if self.current(&owner, &identity, &context).is_err() {
                    let _ = self.close(&owner, &identity);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOOLS: [&str; 5] = [
        "browser_navigate",
        "browser_snapshot",
        "browser_take_screenshot",
        "browser_tabs",
        "browser_click",
    ];

    /// A Desktop that answers every command until told to stop.
    fn desktop(
        sessions: Arc<Sessions>,
        owner: String,
        device: String,
    ) -> std::thread::JoinHandle<Vec<String>> {
        std::thread::spawn(move || {
            let mut seen = Vec::new();
            let (grant, title) = (json!("grant-1"), json!("Schreibtisch"));
            loop {
                let Ok(command) =
                    sessions
                        .relay
                        .poll(&owner, &device, "instance-1", &grant, &title)
                else {
                    return seen;
                };
                // A second registration means the connection was removed between two polls (a withdrawn
                // grant); the real Desktop's next request is then refused by the API, so this one stops.
                if command["reset"] == true && !seen.is_empty() {
                    return seen;
                }
                let Some(method) = command["method"].as_str() else {
                    continue;
                };
                seen.push(method.to_owned());
                let answer = match method {
                    "tools/list" => {
                        json!({"value":{"tools":TOOLS.map(|name| json!({"name":name}))}})
                    }
                    "close" => json!({"value":{}}),
                    "stop" => return seen,
                    _ => json!({"value":{"content":[{"type":"text","text":"ok"}]}}),
                };
                let id = command["id"].as_str().expect("id");
                sessions
                    .relay
                    .reply(&owner, &device, "instance-1", id, &answer)
                    .expect("reply");
                if method == "close" {
                    return seen;
                }
            }
        })
    }

    fn message(result: Outcome<Value>) -> String {
        match result {
            Err(Failure::Value(detail)) => detail,
            other => panic!("unexpected {other:?}"),
        }
    }

    #[test]
    fn desktop_browser_follows_takeover_replay_and_revocation() {
        let sessions = Sessions::new(Arc::new(Registry::new(None, "")));
        let (owner, device, context, identity) = (
            Uuid::new_v4().to_string(),
            Uuid::new_v4().to_string(),
            Uuid::new_v4().to_string(),
            Uuid::new_v4().to_string(),
        );
        assert_eq!(
            message(sessions.start(&owner, &identity, &context, "desktop-none")),
            "Bitte zuerst einen Browserrechner freigeben."
        );
        let worker = desktop(sessions.clone(), owner.clone(), device.clone());
        let provider = format!("desktop-{}", device.replace('-', ""));
        let deadline = Instant::now() + Duration::from_secs(5);
        while !sessions.relay.providers(&owner).contains_key(&provider) {
            assert!(Instant::now() < deadline);
            std::thread::sleep(Duration::from_millis(10));
        }
        let started = sessions
            .start(&owner, &identity, &context, &provider)
            .expect("start");
        assert_eq!(
            (started["paused"].as_bool(), started["revision"].as_i64()),
            (Some(false), Some(1))
        );
        assert_eq!(
            sessions.listing(&owner, &context).expect("listing")["items"][0]["id"],
            identity.as_str()
        );
        assert!(
            sessions
                .listing(&owner, &Uuid::new_v4().to_string())
                .expect("other")["items"]
                .as_array()
                .expect("items")
                .is_empty()
        );
        let click = json!({"name":"browser_click","arguments":{"ref":"e1"}});
        let call = Uuid::new_v4().to_string();
        let first = sessions
            .call(
                &owner,
                &identity,
                &context,
                "tools/call",
                &click,
                false,
                Some(&call),
            )
            .expect("call");
        assert_eq!(first["content"][0]["text"], "ok");
        // The same call id is never executed twice, and never with other parameters.
        let replay = sessions
            .call(
                &owner,
                &identity,
                &context,
                "tools/call",
                &click,
                false,
                Some(&call),
            )
            .expect("replay");
        assert_eq!(replay["isError"], true);
        let other = json!({"name":"browser_click","arguments":{"ref":"e2"}});
        assert_eq!(
            message(sessions.call(
                &owner,
                &identity,
                &context,
                "tools/call",
                &other,
                false,
                Some(&call)
            )),
            "Eine wiederholte Browseraktion enthält andere Angaben."
        );
        assert_eq!(
            message(sessions.call(
                &owner,
                &identity,
                &context,
                "tools/call",
                &click,
                true,
                None
            )),
            "Bitte zuerst den Browser übernehmen."
        );
        assert_eq!(
            message(sessions.call(
                &owner,
                &identity,
                &context,
                "tools/call",
                &json!({"name":"shell"}),
                false,
                None
            )),
            "Dieses Browserwerkzeug ist nicht verfügbar."
        );
        let taken = sessions
            .change(&owner, &identity, &context, &json!(1), &json!(true))
            .expect("takeover");
        assert_eq!(
            (taken["paused"].as_bool(), taken["revision"].as_i64()),
            (Some(true), Some(2))
        );
        assert_eq!(
            message(sessions.call(
                &owner,
                &identity,
                &context,
                "tools/call",
                &click,
                false,
                None
            )),
            "Der Browser ist von dir übernommen. Lumen wartet auf die Rückgabe."
        );
        assert!(
            sessions
                .call(
                    &owner,
                    &identity,
                    &context,
                    "tools/call",
                    &click,
                    true,
                    None
                )
                .is_ok()
        );
        assert_eq!(
            message(sessions.change(&owner, &identity, &context, &json!(1), &json!(false))),
            "Die Browsersteuerung wurde inzwischen geändert."
        );
        // A withdrawn grant removes the Desktop: the session is no longer available.
        sessions
            .relay
            .grants(&owner, &json!({device.clone():"grant-2"}));
        assert!(sessions.check(&owner, &identity, &context).is_err());
        sessions.close(&owner, &identity).expect("close");
        let seen = worker.join().expect("desktop");
        assert_eq!(seen[..2], ["start", "tools/list"]);
        assert!(
            sessions.listing(&owner, &context).expect("listing")["items"]
                .as_array()
                .expect("items")
                .is_empty()
        );
    }

    #[test]
    fn foreign_grants_and_stale_desktops_neither_revoke_nor_appear() {
        let relay = Relay::default();
        let (owner, other) = (Uuid::new_v4().to_string(), Uuid::new_v4().to_string());
        let (device, quiet) = (Uuid::new_v4().to_string(), Uuid::new_v4().to_string());
        for desktop in [&device, &quiet] {
            relay
                .poll(&owner, desktop, "i", &json!("g"), &json!("Desktop"))
                .expect("reset");
        }
        assert_eq!(relay.providers(&owner).len(), 2);
        // Another owner's grants touch nothing of this owner, and see nothing of it.
        relay.grants(&other, &json!({}));
        assert_eq!(relay.providers(&owner).len(), 2);
        assert!(relay.providers(&other).is_empty());
        // A Desktop that stopped polling 91 seconds ago is no longer offered or reachable.
        let target =
            relay.providers(&owner)[&format!("desktop-{}", quiet.replace('-', ""))].clone();
        relay
            .state
            .lock()
            .expect("relay")
            .peers
            .get_mut(&(owner.clone(), quiet.clone()))
            .expect("peer")
            .seen -= Duration::from_secs(91);
        assert_eq!(relay.providers(&owner).len(), 1);
        assert!(
            relay
                .request(&owner, &target, "s", "start", &json!({}))
                .is_err()
        );
        // A changed grant of the owner removes the Desktop.
        relay.grants(&owner, &json!({device.clone():"changed"}));
        assert!(relay.providers(&owner).is_empty());
    }

    #[test]
    fn a_waiting_request_ends_when_its_grant_is_withdrawn() {
        let relay = Arc::new(Relay::default());
        let (owner, device) = (Uuid::new_v4().to_string(), Uuid::new_v4().to_string());
        relay
            .poll(&owner, &device, "i", &json!("g"), &json!("Desktop"))
            .expect("reset");
        let target = relay
            .providers(&owner)
            .into_iter()
            .next()
            .expect("provider")
            .1;
        let waiting = {
            let (relay, owner) = (relay.clone(), owner.clone());
            std::thread::spawn(move || relay.request(&owner, &target, "s", "start", &json!({})))
        };
        std::thread::sleep(Duration::from_millis(100));
        relay.grants(&owner, &json!({}));
        let started = Instant::now();
        assert!(waiting.join().expect("request").is_err());
        assert!(started.elapsed() < Duration::from_secs(2));
        let state = relay.state.lock().expect("relay");
        assert!(state.calls.is_empty() && state.peers.is_empty());
    }

    /// A Desktop that keeps the id of a snapshot command in `held` instead of answering it.
    fn slow_desktop(
        sessions: Arc<Sessions>,
        owner: String,
        device: String,
        held: Arc<Mutex<Option<String>>>,
    ) -> std::thread::JoinHandle<Vec<String>> {
        std::thread::spawn(move || {
            let mut seen = Vec::new();
            let (grant, title) = (json!("grant-1"), json!("Schreibtisch"));
            loop {
                let Ok(command) =
                    sessions
                        .relay
                        .poll(&owner, &device, "instance-1", &grant, &title)
                else {
                    return seen;
                };
                let (Some(method), Some(id)) = (command["method"].as_str(), command["id"].as_str())
                else {
                    continue;
                };
                seen.push(method.to_owned());
                // The late answer of a held action arrives right before the session's close is answered.
                if method == "close"
                    && let Some(late) = held.lock().expect("held").take()
                {
                    let _ = sessions.relay.reply(
                        &owner,
                        &device,
                        "instance-1",
                        &late,
                        &json!({"value":{"content":[]}}),
                    );
                }
                if method == "tools/call" && command["params"]["name"] == "browser_snapshot" {
                    *held.lock().expect("held") = Some(id.to_owned());
                    continue;
                }
                let answer = match method {
                    "tools/list" => {
                        json!({"value":{"tools":TOOLS.map(|name| json!({"name":name}))}})
                    }
                    _ => json!({"value":{"content":[{"type":"text","text":"ok"}]}}),
                };
                sessions
                    .relay
                    .reply(&owner, &device, "instance-1", id, &answer)
                    .expect("reply");
                if method == "close" {
                    return seen;
                }
            }
        })
    }

    #[test]
    fn takeover_and_closing_never_wait_for_a_running_action() {
        let sessions = Sessions::new(Arc::new(Registry::new(None, "")));
        let (owner, device, context, identity) = (
            Uuid::new_v4().to_string(),
            Uuid::new_v4().to_string(),
            Uuid::new_v4().to_string(),
            Uuid::new_v4().to_string(),
        );
        let held = Arc::new(Mutex::new(None::<String>));
        let waiting = |held: &Arc<Mutex<Option<String>>>| {
            let deadline = Instant::now() + Duration::from_secs(5);
            while held.lock().expect("held").is_none() {
                assert!(Instant::now() < deadline);
                std::thread::sleep(Duration::from_millis(10));
            }
        };
        let worker = slow_desktop(
            sessions.clone(),
            owner.clone(),
            device.clone(),
            held.clone(),
        );
        let provider = format!("desktop-{}", device.replace('-', ""));
        let deadline = Instant::now() + Duration::from_secs(5);
        while !sessions.relay.providers(&owner).contains_key(&provider) {
            assert!(Instant::now() < deadline);
            std::thread::sleep(Duration::from_millis(10));
        }
        sessions
            .start(&owner, &identity, &context, &provider)
            .expect("start");
        // Even an unpaused browser accepts no changing tab action from the user before a takeover.
        let close_tab = json!({"name":"browser_tabs","arguments":{"action":"close"}});
        assert_eq!(
            message(sessions.call(
                &owner,
                &identity,
                &context,
                "tools/call",
                &close_tab,
                true,
                None
            )),
            "Bitte zuerst den Browser übernehmen."
        );
        let snapshot = json!({"name":"browser_snapshot"});
        let running = {
            let (sessions, owner, identity, context, snapshot) = (
                sessions.clone(),
                owner.clone(),
                identity.clone(),
                context.clone(),
                snapshot.clone(),
            );
            std::thread::spawn(move || {
                sessions.call(
                    &owner,
                    &identity,
                    &context,
                    "tools/call",
                    &snapshot,
                    false,
                    None,
                )
            })
        };
        waiting(&held);
        // The takeover is marked at once while Lumen's action is still on the Desktop.
        let started = Instant::now();
        let taken = sessions
            .change(&owner, &identity, &context, &json!(1), &json!(true))
            .expect("takeover");
        assert!(taken["paused"] == true && started.elapsed() < Duration::from_secs(1));
        let id = held.lock().expect("held").take().expect("held id");
        sessions
            .relay
            .reply(
                &owner,
                &device,
                "instance-1",
                &id,
                &json!({"value":{"content":[]}}),
            )
            .expect("late reply");
        assert!(running.join().expect("action").is_ok());
        assert_eq!(
            message(sessions.call(
                &owner,
                &identity,
                &context,
                "tools/call",
                &snapshot,
                false,
                None
            )),
            "Der Browser ist von dir übernommen. Lumen wartet auf die Rückgabe."
        );
        // Only looking does not keep an idle browser alive.
        let touched = |sessions: &Sessions| {
            let session = sessions
                .current(&owner, &identity, &context)
                .expect("session");
            session.changing.lock().expect("state").touched
        };
        let before = touched(&sessions);
        let screenshot = json!({"name":"browser_take_screenshot"});
        sessions
            .call(
                &owner,
                &identity,
                &context,
                "tools/call",
                &screenshot,
                true,
                None,
            )
            .expect("screenshot");
        assert_eq!(touched(&sessions), before);
        // Closing during an action ends it without its late answer.
        let late = {
            let (sessions, owner, identity, context, snapshot) = (
                sessions.clone(),
                owner.clone(),
                identity.clone(),
                context.clone(),
                snapshot.clone(),
            );
            std::thread::spawn(move || {
                sessions.call(
                    &owner,
                    &identity,
                    &context,
                    "tools/call",
                    &snapshot,
                    true,
                    None,
                )
            })
        };
        waiting(&held);
        sessions.close(&owner, &identity).expect("close");
        assert_eq!(
            message(late.join().expect("late")),
            "Diese Browsersitzung ist nicht verfügbar."
        );
        assert!(
            worker
                .join()
                .expect("desktop")
                .contains(&"close".to_owned())
        );
    }

    #[test]
    fn a_desktop_answer_must_be_requested_claimed_and_single() {
        let relay = Relay::default();
        let (owner, device) = (Uuid::new_v4().to_string(), Uuid::new_v4().to_string());
        let (grant, title) = (json!("g"), json!("Desktop"));
        assert_eq!(
            relay
                .poll(&owner, &device, "i", &grant, &title)
                .expect("reset"),
            json!({"reset":true})
        );
        let unknown = Uuid::new_v4().to_string();
        assert!(
            relay
                .reply(&owner, &device, "i", &unknown, &json!({"value":{}}))
                .is_err()
        );
        let target = relay
            .providers(&owner)
            .into_iter()
            .next()
            .expect("provider")
            .1;
        assert!(
            relay
                .request(
                    &owner,
                    &json!({"desktop":device,"instance":"other","grant":"g"}),
                    "s",
                    "start",
                    &json!({})
                )
                .is_err()
        );
        assert_eq!(target["instance"], "i");
        // A new instance of the same Desktop replaces the old mailbox.
        assert_eq!(
            relay
                .poll(&owner, &device, "j", &grant, &title)
                .expect("reset"),
            json!({"reset":true})
        );
        assert!(
            relay
                .request(&owner, &target, "s", "start", &json!({}))
                .is_err()
        );
    }
}
