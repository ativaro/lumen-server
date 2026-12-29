//! Which languages scans and photos are read in: what a person's browser said first, then their choice in Settings.
//! `server/text_languages.txt` names the languages the images carry; the list Tesseract takes is made in the database
//! (`lumen_text_languages`).
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::PgConnection;
use uuid::Uuid;

const TABLE: &str = include_str!("../../server/text_languages.txt");

/// The list Tesseract takes (`fra+deu+eng`). Only the database makes one, so that every reading path says whose
/// languages it reads in.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Languages(String);

impl Languages {
    pub(crate) fn as_str(&self) -> &str {
        &self.0
    }

    /// What a preparation of the search index was read with; one from before there were languages: German and English.
    pub(crate) fn of_preparation(resume: &Value) -> Self {
        Self(resume["languages"].as_str().unwrap_or("deu+eng").into())
    }
}

/// Of the person whose request this is.
pub(crate) async fn of_person(tx: &mut RequestTransaction) -> Result<Languages, sqlx::Error> {
    let person = tx.session.id;
    of(tx.connection(), &[person]).await
}

pub(crate) async fn of(db: &mut PgConnection, people: &[Uuid]) -> Result<Languages, sqlx::Error> {
    sqlx::query_scalar("SELECT lumen_text_languages($1)")
        .bind(people)
        .fetch_one(db)
        .await
        .map(Languages)
}

/// Of a file: its owner's and those of whoever uploaded it.
pub async fn of_file(db: &mut PgConnection, row: &Value) -> Result<Languages, sqlx::Error> {
    let people: Vec<Uuid> = [&row["data_owner"]["user_id"], &row["author_id"]]
        .into_iter()
        .filter_map(|id| id.as_str()?.parse().ok())
        .collect();
    of(db, &people).await
}

/// Code and language tags of every language in the table.
fn table() -> impl Iterator<Item = (&'static str, std::str::SplitWhitespace<'static>)> {
    TABLE
        .lines()
        .filter(|line| !line.starts_with('#'))
        .filter_map(|line| {
            let mut words = line.split_whitespace();
            Some((words.next()?, words))
        })
}

/// The Tesseract code of a browser's language tag: of the longest leading part of it that the table names.
fn code(tag: &str) -> Option<&'static str> {
    let mut part = tag;
    loop {
        if let Some((code, _)) =
            table().find(|(_, tags)| tags.clone().any(|known| known.eq_ignore_ascii_case(part)))
        {
            return Some(code);
        }
        part = &part[..part.rfind('-')?];
    }
}

/// What a browser's first word stores: its language, then German. Both can be removed; English is always read and
/// never kept.
pub(crate) fn reported(tag: &str) -> Vec<&'static str> {
    let mut list: Vec<&str> = code(tag)
        .into_iter()
        .chain(["deu"])
        .filter(|code| *code != "eng")
        .collect();
    list.dedup();
    list
}

/// Her choice (German where she never said any) and what she can choose from.
async fn shown(tx: &mut RequestTransaction) -> Result<Json<Value>, ApiError> {
    let chosen: Option<Option<Vec<String>>> =
        sqlx::query_scalar("SELECT languages FROM document_preferences WHERE user_id=lumen_uid()")
            .fetch_optional(tx.connection())
            .await?;
    let offered: Vec<Value> = table()
        .filter(|(code, _)| *code != "eng")
        .map(|(code, mut tags)| json!({"code":code,"tag":tags.next()}))
        .collect();
    Ok(Json(json!({
        "languages": chosen.flatten().unwrap_or_else(|| vec!["deu".into()]),
        "offered": offered,
    })))
}

pub async fn read(State(db): State<Database>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    let value = shown(&mut tx).await?;
    tx.commit().await?;
    Ok(value)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Choice {
    languages: Vec<String>,
}

pub async fn change(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(request.headers(), &Method::PUT, Scope::Profile)
        .await?;
    let raw = axum::body::to_bytes(request.into_body(), 4096)
        .await
        .map_err(|_| invalid())?;
    let body: Choice = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    let mut chosen: Vec<&str> = Vec::new();
    for wanted in &body.languages {
        let (code, _) = table()
            .find(|(code, _)| code == wanted && *code != "eng")
            .ok_or_else(invalid)?;
        if !chosen.contains(&code) {
            chosen.push(code);
        }
    }
    sqlx::query("INSERT INTO document_preferences(user_id,languages) VALUES(lumen_uid(),$1) ON CONFLICT(user_id) DO UPDATE SET languages=excluded.languages")
        .bind(chosen)
        .execute(tx.connection())
        .await?;
    let value = shown(&mut tx).await?;
    tx.commit().await?;
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_browsers_language_is_kept_before_german_and_english_is_never_kept() {
        for (tag, list) in [
            ("de-DE", &["deu"][..]),
            ("en-US", &["deu"]),
            ("fr", &["fra", "deu"]),
            ("FR-ca", &["fra", "deu"]),
            ("zh-CN", &["chi_sim", "deu"]),
            ("zh", &["chi_sim", "deu"]),
            ("zh-TW", &["chi_tra", "deu"]),
            ("zh-Hant-HK", &["chi_tra", "deu"]),
            ("zh-Hans-HK", &["chi_sim", "deu"]),
            ("iw-IL", &["heb", "deu"]),
            // Not in the images: read as before.
            ("nb-NO", &["deu"]),
            ("", &["deu"]),
        ] {
            assert_eq!(reported(tag), list, "{tag}");
        }
    }

    #[test]
    fn every_line_of_the_table_names_a_code_and_a_tag_once() {
        let mut seen = std::collections::HashSet::new();
        for (code, tags) in table() {
            assert!(
                code.bytes().all(|b| b.is_ascii_lowercase() || b == b'_'),
                "{code}"
            );
            assert!(seen.insert(code.to_string()), "{code} twice");
            let tags: Vec<_> = tags.collect();
            assert!(!tags.is_empty(), "{code} has no tag");
            for tag in tags {
                assert!(seen.insert(tag.to_ascii_lowercase()), "{tag} twice");
            }
        }
    }
}
