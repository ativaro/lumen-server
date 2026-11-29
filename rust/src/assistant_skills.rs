//! Public, fixed product skill texts for stock OpenCode discovery; never account data.
use crate::api::ApiError;
use axum::{
    Json,
    extract::Path,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde_json::{Value, json};

/// The shared `normal` skills of `server/native_skills.json`, compiled in with their exact bytes.
const SHARED: [(&str, &[u8]); 11] = [
    (
        "lumen-memory",
        include_bytes!("../../server/skills/lumen-memory/SKILL.md"),
    ),
    (
        "lumen-audio",
        include_bytes!("../../server/skills/lumen-audio/SKILL.md"),
    ),
    (
        "lumen-service-access",
        include_bytes!("../../server/skills/lumen-service-access/SKILL.md"),
    ),
    (
        "lumen-project-tasks",
        include_bytes!("../../server/skills/lumen-project-tasks/SKILL.md"),
    ),
    (
        "lumen-documents",
        include_bytes!("../../server/skills/lumen-documents/SKILL.md"),
    ),
    (
        "lumen-inbox",
        include_bytes!("../../server/skills/lumen-inbox/SKILL.md"),
    ),
    (
        "lumen-browser",
        include_bytes!("../../server/skills/lumen-browser/SKILL.md"),
    ),
    (
        "lumen-morning-overview",
        include_bytes!("../../server/skills/lumen-morning-overview/SKILL.md"),
    ),
    (
        "lumen-day-watch",
        include_bytes!("../../server/skills/lumen-day-watch/SKILL.md"),
    ),
    (
        "lumen-initiative",
        include_bytes!("../../server/skills/lumen-initiative/SKILL.md"),
    ),
    (
        "lumen-infrastructure",
        include_bytes!("../../server/skills/lumen-infrastructure/SKILL.md"),
    ),
];

fn version(bytes: &[u8]) -> String {
    ring::digest::digest(&ring::digest::SHA256, bytes)
        .as_ref()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

pub(crate) async fn index() -> Json<Value> {
    Json(json!({"skills": SHARED
        .iter()
        .map(|(name, bytes)| json!({"name":name,"files":["SKILL.md"],"version":version(bytes)}))
        .collect::<Vec<_>>()}))
}

pub(crate) async fn read(Path(name): Path<String>) -> Result<Response, ApiError> {
    let (_, bytes) = SHARED
        .iter()
        .find(|(known, _)| *known == name)
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Skill nicht gefunden."))?;
    Ok(([("content-type", "text/markdown; charset=utf-8")], *bytes).into_response())
}

#[cfg(test)]
mod tests {
    #[test]
    fn compiled_skills_match_the_shared_engine_list() {
        let names: serde_json::Value =
            serde_json::from_str(include_str!("../../server/native_skills.json")).unwrap();
        let shared = super::SHARED.iter().map(|(n, _)| *n).collect::<Vec<_>>();
        assert_eq!(names["normal"], serde_json::json!(shared));
    }
}
