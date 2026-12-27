//! Opaque upstream handles are scoped to one grant and one task, and stay in RAM.
use crate::api::ApiError;
use axum::http::StatusCode;
use base64::Engine;
use ring::rand::SecureRandom;
use std::{
    collections::{HashMap, HashSet},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

#[derive(Clone, PartialEq, Eq)]
pub(crate) struct Scope {
    pub grant: String,
    pub task: String,
}
struct Entry {
    scope: Scope,
    event: bool,
    alias: String,
    upstream: String,
    expires: Instant,
}
#[derive(Default)]
pub(crate) struct Sessions {
    entries: Vec<Entry>,
    active: HashMap<String, usize>,
    forgotten: HashSet<String>,
}
pub(crate) type Shared = Arc<Mutex<Sessions>>;
pub(crate) struct Active {
    state: Shared,
    grant: String,
}

pub(crate) const GONE: &str = "Die MCP-Sitzung ist nicht mehr verfügbar.";
fn denied() -> ApiError {
    ApiError(StatusCode::CONFLICT, GONE)
}
/// Beyond a limit goes the handle nobody used the longest, one of an event before one of a session.
fn forget_oldest(entries: &mut Vec<Entry>, which: impl Fn(&Entry) -> bool) {
    let oldest = entries
        .iter()
        .enumerate()
        .filter(|(_, e)| which(e))
        .min_by_key(|(_, e)| (!e.event, e.expires))
        .map(|(index, _)| index);
    if let Some(index) = oldest {
        entries.remove(index);
    }
}
fn lock(state: &Shared) -> std::sync::MutexGuard<'_, Sessions> {
    state.lock().unwrap_or_else(|e| e.into_inner())
}

impl Drop for Active {
    fn drop(&mut self) {
        let mut state = lock(&self.state);
        if let Some(count) = state.active.get_mut(&self.grant) {
            *count = count.saturating_sub(1);
            if *count == 0 {
                state.active.remove(&self.grant);
                state.forgotten.remove(&self.grant);
            }
        }
    }
}

/// An exchange of the connection begins. How many run at once is up to who calls (a run has four places,
/// `tool_host`) and to the service.
pub(crate) fn enter(state: &Shared, scope: &Scope) -> Result<Active, ApiError> {
    if !crate::mcp_frames::text(&scope.grant, 200) || !crate::mcp_frames::text(&scope.task, 200) {
        return Err(denied());
    }
    let mut value = lock(state);
    *value.active.entry(scope.grant.clone()).or_default() += 1;
    Ok(Active {
        state: state.clone(),
        grant: scope.grant.clone(),
    })
}

pub(crate) fn resolve(
    state: &Shared,
    scope: &Scope,
    alias: &str,
    event: bool,
) -> Result<String, ApiError> {
    let mut value = lock(state);
    value.entries.retain(|e| e.expires > Instant::now());
    let entry = value
        .entries
        .iter_mut()
        .find(|e| e.scope == *scope && e.event == event && e.alias == alias)
        .ok_or_else(denied)?;
    entry.expires = Instant::now() + Duration::from_secs(3600);
    Ok(entry.upstream.clone())
}

pub(crate) fn bind(
    state: &Shared,
    scope: &Scope,
    upstream: &str,
    event: bool,
) -> Result<String, ApiError> {
    let mut value = lock(state);
    value.entries.retain(|e| e.expires > Instant::now());
    if value.forgotten.contains(&scope.grant) {
        return Err(denied());
    }
    if let Some(entry) = value
        .entries
        .iter_mut()
        .find(|e| e.scope == *scope && e.event == event && e.upstream == upstream)
    {
        entry.expires = Instant::now() + Duration::from_secs(3600);
        return Ok(entry.alias.clone());
    }
    // Per run and connection, so that a service cannot fill the memory; a person's other runs do not count here.
    let mine = |e: &Entry| e.scope == *scope && e.event == event;
    if value.entries.iter().filter(|e| mine(e)).count() >= if event { 128 } else { 16 } {
        forget_oldest(&mut value.entries, mine);
    }
    if value.entries.len() >= 4096 {
        forget_oldest(&mut value.entries, |_| true);
    }
    let mut bytes = [0; 32];
    ring::rand::SystemRandom::new()
        .fill(&mut bytes)
        .map_err(|_| denied())?;
    let alias = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes);
    value.entries.push(Entry {
        scope: scope.clone(),
        event,
        alias: alias.clone(),
        upstream: upstream.to_owned(),
        expires: Instant::now() + Duration::from_secs(3600),
    });
    Ok(alias)
}

pub(crate) fn remove_scope(state: &Shared, scope: &Scope) {
    lock(state).entries.retain(|e| e.scope != *scope);
}
pub(crate) fn forget(state: &Shared, grant: &str) {
    let mut value = lock(state);
    value.entries.retain(|e| e.scope.grant != grant);
    if value.active.contains_key(grant) {
        value.forgotten.insert(grant.to_owned());
    }
}
pub(crate) fn task_keys(state: &Shared, grant: &str) -> HashSet<String> {
    let mut value = lock(state);
    value.entries.retain(|e| e.expires > Instant::now());
    value
        .entries
        .iter()
        .filter(|e| e.scope.grant == grant)
        .map(|e| e.scope.task.clone())
        .collect()
}
pub(crate) fn forget_tasks(state: &Shared, grant: &str, finished: &HashSet<String>) {
    lock(state)
        .entries
        .retain(|e| e.scope.grant != grant || !finished.contains(&e.scope.task));
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn handles_cannot_cross_scopes_or_return_after_revocation() {
        let state = Shared::default();
        let scope = Scope {
            grant: "grant".into(),
            task: "task".into(),
        };
        let active = enter(&state, &scope).unwrap_or_else(|_| panic!("slot"));
        let alias = bind(&state, &scope, "upstream", false).unwrap_or_else(|_| panic!("session"));
        assert_ne!(alias, "upstream");
        assert!(resolve(&state, &scope, &alias, false).is_ok());
        assert!(
            resolve(
                &state,
                &Scope {
                    grant: "other".into(),
                    task: "task".into()
                },
                &alias,
                false
            )
            .is_err()
        );
        assert!(
            resolve(
                &state,
                &Scope {
                    grant: "grant".into(),
                    task: "other".into()
                },
                &alias,
                false
            )
            .is_err()
        );
        forget(&state, "grant");
        assert!(resolve(&state, &scope, &alias, false).is_err());
        assert!(bind(&state, &scope, "new", false).is_err());
        drop(active);
        assert!(lock(&state).active.is_empty());
        assert!(lock(&state).forgotten.is_empty());
    }
    #[test]
    fn a_limit_forgets_the_handle_unused_the_longest_and_refuses_nothing() {
        let state = Shared::default();
        let scope = Scope {
            grant: "grant".into(),
            task: "task".into(),
        };
        let many = (0..100)
            .map(|_| enter(&state, &scope).unwrap_or_else(|_| panic!("slot")))
            .collect::<Vec<_>>();
        drop(many);
        let session = bind(&state, &scope, "session", false).unwrap_or_else(|_| panic!("session"));
        let first = bind(&state, &scope, "first", true).unwrap_or_else(|_| panic!("event"));
        for n in 0..140 {
            bind(&state, &scope, &format!("event{n}"), true).unwrap_or_else(|_| panic!("event"));
        }
        assert_eq!(lock(&state).entries.len(), 129);
        assert!(resolve(&state, &scope, &first, true).is_err());
        assert!(resolve(&state, &scope, &session, false).is_ok());
        // Twenty runs of hers at the same service, and one whose service hands out a new session every time.
        for n in 0..20 {
            let run = Scope {
                grant: "grant".into(),
                task: format!("run{n}"),
            };
            bind(&state, &run, "upstream", false).unwrap_or_else(|_| panic!("run {n}"));
        }
        for n in 0..40 {
            assert!(resolve(&state, &scope, &session, false).is_ok());
            bind(&state, &scope, &format!("new{n}"), false).unwrap_or_else(|_| panic!("new {n}"));
        }
        let kept = |task: &str, event: bool| {
            let value = lock(&state);
            let mine = |e: &&Entry| e.scope.task == task && e.event == event;
            value.entries.iter().filter(mine).count()
        };
        assert_eq!(
            (kept("task", false), kept("task", true), kept("run0", false)),
            (16, 128, 1)
        );
        assert!(resolve(&state, &scope, &session, false).is_ok());
        assert_eq!(task_keys(&state, "grant").len(), 21);
        forget_tasks(
            &state,
            "grant",
            &(0..20).map(|n| format!("run{n}")).collect(),
        );
        assert_eq!(task_keys(&state, "grant"), HashSet::from(["task".into()]));
        forget_tasks(&state, "grant", &HashSet::from(["task".into()]));
        assert!(lock(&state).entries.is_empty());
        bind(&state, &scope, "session", false).unwrap_or_else(|_| panic!("session"));
        remove_scope(&state, &scope);
        assert!(lock(&state).entries.is_empty());
    }
}
