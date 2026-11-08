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

fn denied() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die MCP-Sitzung ist nicht mehr verfügbar.",
    )
}
fn busy() -> ApiError {
    ApiError(
        StatusCode::TOO_MANY_REQUESTS,
        "Zu viele aktive MCP-Sitzungen.",
    )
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

pub(crate) fn enter(state: &Shared, scope: &Scope) -> Result<Active, ApiError> {
    if !crate::mcp_frames::text(&scope.grant, 200) || !crate::mcp_frames::text(&scope.task, 200) {
        return Err(denied());
    }
    let mut value = lock(state);
    let active = value.active.entry(scope.grant.clone()).or_default();
    if *active >= 4 {
        return Err(busy());
    }
    *active += 1;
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
    let related = value
        .entries
        .iter()
        .filter(|e| e.scope.grant == scope.grant && e.event == event)
        .count();
    if event && related >= 128 {
        let index = value
            .entries
            .iter()
            .position(|e| e.scope.grant == scope.grant && e.event)
            .ok_or_else(busy)?;
        value.entries.remove(index);
    } else if !event && related >= 16 {
        return Err(busy());
    }
    if value.entries.len() >= 512 {
        let index = value
            .entries
            .iter()
            .position(|e| e.event)
            .ok_or_else(busy)?;
        value.entries.remove(index);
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
    fn limits_preserve_sessions_and_evict_only_old_event_handles() {
        let state = Shared::default();
        let scope = Scope {
            grant: "grant".into(),
            task: "task".into(),
        };
        let slots = (0..4)
            .map(|_| enter(&state, &scope).unwrap_or_else(|_| panic!("slot")))
            .collect::<Vec<_>>();
        assert!(enter(&state, &scope).is_err());
        drop(slots);
        let session = bind(&state, &scope, "session", false).unwrap_or_else(|_| panic!("session"));
        let first = bind(&state, &scope, "first", true).unwrap_or_else(|_| panic!("event"));
        for n in 0..140 {
            bind(&state, &scope, &format!("event{n}"), true).unwrap_or_else(|_| panic!("event"));
        }
        assert_eq!(lock(&state).entries.len(), 129);
        assert!(resolve(&state, &scope, &first, true).is_err());
        assert!(resolve(&state, &scope, &session, false).is_ok());
        assert_eq!(task_keys(&state, "grant"), HashSet::from(["task".into()]));
        forget_tasks(&state, "grant", &HashSet::from(["task".into()]));
        assert!(lock(&state).entries.is_empty());
        bind(&state, &scope, "session", false).unwrap_or_else(|_| panic!("session"));
        remove_scope(&state, &scope);
        assert!(lock(&state).entries.is_empty());
    }
}
