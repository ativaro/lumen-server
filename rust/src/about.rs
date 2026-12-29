//! `lumen_about`: what Lumen is and how it stands for the caller, one section per call. Apps,
//! settings, search modes, limits and „What’s new“ (in English) come from
//! `server/lumen_about.json`, the file the web navigation, app catalog and Settings read too; the
//! account section reads the caller's own rows the way the matching Settings pages do. Read-only,
//! never a secret.
use crate::{
    access::{Device, ToolCall},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::sync::LazyLock;

pub(crate) static ABOUT: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../server/lumen_about.json"))
        .expect("packaged description of Lumen")
});
const SHARED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Den Stand deines Kontos nennt Lumen nur in einem persönlichen Gespräch, nicht dort, wo andere mitlesen.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    section: String,
}

pub(crate) async fn main_address(call: &mut ToolCall) -> Result<String, ApiError> {
    let installation = std::env::var("LUMEN_ORIGIN")
        .unwrap_or_default()
        .trim_end_matches('/')
        .to_owned();
    Ok(crate::access::Database::main_on(call.request.connection(), &installation).await?)
}

fn apps(origin: &str) -> Value {
    let rows: Vec<Value> = ABOUT["apps"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|app| {
            // `text` is the one short sentence of the app's tile; an app that needs more has `detail`.
            json!({"name":app["name"],"text":app.get("detail").unwrap_or(&app["text"]),"way":app["way"],
                "url":format!("{origin}/?app={}", app["id"].as_str().unwrap_or_default())})
        })
        .collect();
    json!({"apps":rows})
}

fn settings(admin: bool, origin: &str) -> Value {
    let settings = &ABOUT["settings"];
    let visible: Vec<_> = settings["sections"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|item| admin || item["scope"] != "server")
        .collect();
    let mut rows = Vec::new();
    let mut links = Vec::new();
    for group in settings["groups"].as_array().into_iter().flatten() {
        for id in group["sections"].as_array().into_iter().flatten() {
            // A group may list a page that does not exist yet; it then has no entry and grants no access.
            if let Some(item) = visible.iter().find(|item| item["id"] == *id) {
                rows.push(json!({"title":item["title"],"text":item["description"],"group":group["title"],
                    "way":format!("Einstellungen → {}", item["title"].as_str().unwrap_or_default()),
                    "url":format!("{origin}/?app=settings&section={}", id.as_str().unwrap_or_default())}));
                // A link is shown only with its visible anchor. It has no section URL or editor.
                for link in settings["links"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter(|l| l["after"] == *id)
                {
                    links.push(json!({"title":link["title"],"text":link["description"],"group":group["title"],
                        "url":format!("{origin}{}", link["href"].as_str().unwrap_or_default())}));
                }
            }
        }
    }
    json!({"open":"Knopf „Einstellungen“ (Zahnrad) oben rechts; links stehen die Bereiche, oben ein Suchfeld.","sections":rows,"links":links})
}

fn version() -> Value {
    let mut news = ABOUT["news"].as_array().cloned().unwrap_or_default();
    // The German text is for the web page; the model reads the English one and answers in the person's language.
    for entry in &mut news {
        entry.as_object_mut().map(|entry| entry.remove("de"));
    }
    // Everything the installed version brought, however many entries that are, and never fewer than six.
    let brought = news
        .iter()
        .take_while(|entry| entry["date"] == news[0]["date"])
        .count();
    json!({"installed":news.first().map(|entry| json!({"stage":entry["stage"],"date":entry["date"]})),
        "license":ABOUT["license"],"news":news.into_iter().take(brought.max(6)).collect::<Vec<_>>()})
}

async fn account(call: &mut ToolCall) -> Result<Value, ApiError> {
    let private: bool = sqlx::query_scalar("SELECT NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) WHERE user_id<>lumen_uid())")
        .bind(&call.destination).fetch_one(call.request.connection()).await?;
    if !private {
        return Err(SHARED);
    }
    let user = call.request.session.id;
    let memory = crate::memory_preferences::load(&mut call.request).await?;
    let services = crate::service_access::names(&mut call.request).await?;
    // The last own run the provider limited, in the fixed words the app shows (never the quote).
    // Older runs without a provider trace can only be identified by the previous wording.
    let limited = crate::taskexec_engine::LIMITED;
    let provider: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('state',coalesce(engine_trace->'provider'->>'state','refused'),'at',updated,'text',CASE WHEN state='failed' THEN CASE WHEN error=$2 THEN $1 ELSE error END END) FROM tasks WHERE actor_id=lumen_uid() AND (engine_trace ? 'provider' OR error IN ($1,$2)) AND engine_trace#>>'{provider,state}' IS DISTINCT FROM 'setup' ORDER BY updated DESC LIMIT 1")
        .bind(limited).bind(limited.replace("KI und Modelle", "KI & Modelle")).fetch_optional(call.request.connection()).await?;
    // A paired desktop without device control sees itself only, as in `lumen_devices_list`.
    let only = match call.request.session.device {
        Device::Paired(device)
            if !call
                .request
                .session
                .capabilities
                .iter()
                .any(|held| held == "device_control") =>
        {
            Some(device)
        }
        _ => None,
    };
    let conn = call.request.registry().await?;
    let cipher: Option<String> =
        sqlx::query_scalar("SELECT config_cipher FROM providers WHERE user_id=$1")
            .bind(user)
            .fetch_optional(&mut *conn)
            .await?;
    let cfg = crate::file_storage::config(cipher.as_deref())?;
    let text = |key| crate::provider::text(&cfg, key);
    let model = if text("model").is_empty() || crate::provider::anonymous(&cfg) {
        json!({"configured":false,"setup":"Einstellungen → KI und Modelle"})
    } else {
        json!({"configured":true,"provider":text("provider"),"model":text("model"),"name":text("model_name")})
    };
    let devices: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('name',name,'kind',kind,'last_seen',last_seen,'online',coalesce(last_seen>clock_timestamp()-interval '90 seconds',false)) FROM devices WHERE user_id=$1 AND NOT revoked AND ($2::uuid IS NULL OR id=$2) ORDER BY name")
        .bind(user).bind(only).fetch_all(&mut *conn).await?;
    call.request.actor_role().await?;
    let search = crate::memory_support::search(user).await?;
    let mode = search["mode"].as_str().unwrap_or("unknown");
    Ok(json!({
        "model":model,
        "memory":{"enabled":memory["enabled"],"learn":memory["learn"],"solutions":memory["solutions"],
            "setting":"Einstellungen → Gedächtnis und Lernen"},
        "search":{"mode":mode,"text":ABOUT["search_modes"].get(mode).unwrap_or(&ABOUT["search_modes"]["unknown"]),
            "setting":"Einstellungen → Bedeutungssuche"},
        "devices":devices.into_iter().map(|row| row.0).collect::<Vec<_>>(),
        "services":services,
        "provider_limit":provider.map(|row| row.0),
    }))
}

pub(crate) async fn execute(call: &mut ToolCall) -> Result<Value, ApiError> {
    let input: Input = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    Ok(match input.section.as_str() {
        "lumen" => json!({"what":ABOUT["what"]}),
        "apps" => apps(&main_address(call).await?),
        "settings" => settings(call.request.session.admin, &main_address(call).await?),
        "version" => version(),
        "account" => account(call).await?,
        "limits" => json!({"limits":ABOUT["limits"]}),
        _ => return Err(invalid()),
    })
}

/// The data areas and stores `lumen_app_diagnose` checks for an app of the shared list.
pub(crate) fn diagnosis(app: &str) -> Option<&'static Value> {
    ABOUT["apps"]
        .as_array()?
        .iter()
        .find(|row| row["id"] == app)
        .map(|row| &row["diagnose"])
        .filter(|value| value.is_object())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_listed_app_and_section_is_complete() {
        let ids: Vec<&str> = ABOUT["apps"]
            .as_array()
            .unwrap()
            .iter()
            .map(|app| {
                for field in ["id", "name", "text", "way"] {
                    assert!(app[field].as_str().is_some_and(|v| !v.is_empty()), "{app}");
                }
                app["id"].as_str().unwrap()
            })
            .collect();
        for list in ["navigation", "catalog", "catalog_full"] {
            for id in ABOUT[list].as_array().unwrap() {
                let app = ABOUT["apps"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .find(|a| &a["id"] == id);
                assert!(app.is_some_and(|a| a["icon"].is_string()), "{list}: {id}");
            }
        }
        assert_eq!(
            ids.len(),
            ids.iter().collect::<std::collections::HashSet<_>>().len()
        );
        for item in ABOUT["settings"]["sections"].as_array().unwrap() {
            assert!(matches!(
                item["scope"].as_str(),
                Some("personal" | "apps" | "server")
            ));
            assert!(item["title"].is_string() && item["description"].is_string());
        }
        let news = ABOUT["news"].as_array().unwrap();
        assert!(!news.is_empty());
        assert!(
            news.windows(2)
                .all(|w| w[0]["date"].as_str() >= w[1]["date"].as_str())
        );
    }

    #[test]
    fn settings_follow_the_web_groups_after_filtering() {
        let mut expected = Vec::new();
        for (group, ids) in [
            ("Ich", "general notifications security diagnostics about"),
            (
                "Lumen",
                "persona memory provider extensions automation projects search-model",
            ),
            ("Verbindungen und Geräte", "devices connections permissions"),
            ("Daten und Sicherung", "usage photos apps"),
            (
                "Verwaltung",
                "administration people server-addresses remote microsoft storage server-backup updates code-build",
            ),
        ] {
            expected.extend(ids.split_whitespace().map(|id| (group, id)));
        }
        for (admin, count) in [(false, 18), (true, expected.len())] {
            let result = settings(admin, "");
            let links = result["links"].as_array().unwrap();
            assert_eq!(links.len(), 3);
            assert_eq!(links[0]["group"], "Verbindungen und Geräte");
            assert!(
                links[0]["url"]
                    .as_str()
                    .unwrap()
                    .ends_with("/?app=inbox&area=accounts")
            );
            assert_eq!(links[2]["group"], "Daten und Sicherung");
            let rows = result["sections"].as_array().unwrap();
            assert_eq!(rows.len(), count);
            for (row, (group, id)) in rows.iter().zip(&expected) {
                assert_eq!(row["group"], *group);
                assert!(
                    row["url"]
                        .as_str()
                        .unwrap()
                        .ends_with(&format!("&section={id}"))
                );
            }
        }
        assert_eq!(
            ABOUT["settings"]["sections"].as_array().unwrap().len(),
            expected.len()
        );
    }

    #[test]
    fn invitation_page_has_its_own_title_and_way() {
        let result = settings(true, "");
        let page = result["sections"]
            .as_array()
            .unwrap()
            .iter()
            .find(|row| {
                row["url"]
                    .as_str()
                    .unwrap()
                    .ends_with("/?app=settings&section=administration")
            })
            .unwrap();
        assert_eq!(page["group"], "Verwaltung");
        assert_eq!(page["title"], "Einladungen und System");
        assert_eq!(page["way"], "Einstellungen → Einladungen und System");
    }

    #[test]
    fn server_sections_only_for_administrators() {
        let titles = |admin| -> Vec<String> {
            settings(admin, "")["sections"]
                .as_array()
                .unwrap()
                .iter()
                .map(|row| row["title"].as_str().unwrap().to_owned())
                .collect()
        };
        assert!(titles(true).contains(&"Serverupdates".to_owned()));
        assert!(!titles(false).contains(&"Serverupdates".to_owned()));
        assert!(titles(false).contains(&"Gedächtnis und Lernen".to_owned()));
        let memory = &settings(false, "")["sections"]
            .as_array()
            .unwrap()
            .iter()
            .find(|r| r["title"] == "Gedächtnis und Lernen")
            .unwrap()
            .clone();
        assert_eq!(memory["way"], "Einstellungen → Gedächtnis und Lernen");
        assert!(
            memory["url"]
                .as_str()
                .unwrap()
                .ends_with("/?app=settings&section=memory")
        );
        assert_eq!(version()["installed"]["stage"], ABOUT["news"][0]["stage"]);
        let of_the_version = |news: &Value| {
            let news = news.as_array().unwrap();
            news.iter()
                .filter(|entry| entry["date"] == ABOUT["news"][0]["date"])
                .count()
        };
        assert_eq!(
            of_the_version(&version()["news"]),
            of_the_version(&ABOUT["news"])
        );
        assert_eq!(version()["license"], "AGPL-3.0");
    }
}
