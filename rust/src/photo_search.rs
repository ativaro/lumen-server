//! Photo predicates and ranking shared by the library and Drive's file tool.
//! Names are resolved only within the caller's visible owners, never from query vocabulary.
use crate::{
    api::ApiError,
    drive::named,
    photo_places,
    photo_vector::{self, Reply, Unavailable},
};
use futures_util::TryStreamExt;
use serde_json::{Value, json};
use sqlx::{PgConnection, Postgres, QueryBuilder, Row};
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) type Sql = QueryBuilder<Postgres>;

#[derive(Default)]
struct Names {
    people: Vec<Uuid>,
    albums: Vec<Uuid>,
    cells: Vec<String>,
}

impl Names {
    fn push(&self, sql: &mut Sql) {
        if !self.people.is_empty() {
            sql.push(" OR (f.id,f.data_owner) IN (SELECT file_id,data_owner FROM photo_faces WHERE NOT hidden AND person_id=ANY(")
                .push_bind(self.people.clone()).push("))");
        }
        if !self.albums.is_empty() {
            sql.push(" OR (f.family,f.data_owner) IN (SELECT family,data_owner FROM photo_album_items WHERE album_id=ANY(")
                .push_bind(self.albums.clone()).push("))");
        }
        if !self.cells.is_empty() {
            sql.push(" OR f.id IN (SELECT p.file_id FROM photos p WHERE p.cell=ANY(")
                .push_bind(self.cells.clone())
                .push("))");
        }
    }
}

pub(crate) fn pattern(value: &str) -> String {
    format!(
        "%{}%",
        value
            .replace('\\', "\\\\")
            .replace('%', "\\%")
            .replace('_', "\\_")
    )
}

fn mentions_person(text: &str, name: &str) -> bool {
    let mut capitalized = name
        .split(|c: char| !c.is_alphanumeric())
        .filter(|word| word.starts_with(char::is_uppercase))
        .peekable();
    if capitalized.peek().is_none() {
        named(text, name)
    } else {
        capitalized.any(|word| named(text, word))
    }
}

#[derive(Default)]
pub(crate) struct Terms {
    words: Vec<(String, Names)>,
    mentioned: Names,
}

impl Terms {
    pub async fn load(
        connection: &mut PgConnection,
        text: &str,
        owners: Option<&[String]>,
        albums: bool,
        literal: bool,
    ) -> Result<Self, ApiError> {
        let mut terms = Self::default();
        if literal {
            for word in text.split_whitespace() {
                if !terms.words.iter().any(|(w, _)| w == word) {
                    terms.words.push((word.into(), Names::default()));
                }
            }
        }
        if text.trim().is_empty() {
            return Ok(terms);
        }
        let people: Vec<(Uuid,String)> = sqlx::query_as("SELECT id,name FROM photo_people WHERE $1::text[] IS NULL OR data_owner=ANY(ARRAY(SELECT unnest($1::text[])::lumen_data_owner))")
            .bind(owners).fetch_all(&mut *connection).await?;
        for (id, name) in people {
            if mentions_person(text, &name) {
                terms.mentioned.people.push(id);
            }
            for (word, names) in &mut terms.words {
                if named(&name, word) {
                    names.people.push(id);
                }
            }
        }
        if albums {
            let patterns = terms
                .words
                .iter()
                .map(|(w, _)| pattern(w))
                .collect::<Vec<_>>();
            let titles: Vec<(Uuid,String,Vec<bool>)> = sqlx::query_as("SELECT id,title,ARRAY(SELECT title ILIKE pattern FROM unnest($2::text[]) pattern) FROM photo_albums WHERE $1::text[] IS NULL OR data_owner=ANY(ARRAY(SELECT unnest($1::text[])::lumen_data_owner))")
                .bind(owners).bind(patterns).fetch_all(&mut *connection).await?;
            for (id, title, matches) in titles {
                if named(text, &title) {
                    terms.mentioned.albums.push(id);
                }
                for ((_, names), found) in terms.words.iter_mut().zip(matches) {
                    if found {
                        names.albums.push(id);
                    }
                }
            }
        }
        for town in photo_places::towns(
            connection,
            owners,
            photo_places::Lookup::Search { text, literal },
        )
        .await?
        {
            let Some((name, _)) = town.name.rsplit_once(", ") else {
                continue;
            };
            if named(text, name) {
                terms.mentioned.cells.push(town.cell.clone());
            }
            for (word, names) in &mut terms.words {
                if named(name, word) {
                    names.cells.push(town.cell.clone());
                }
            }
        }
        Ok(terms)
    }

    /// Subqueries are sets. PostgreSQL does not need one lookup per picture per source.
    pub fn literal(&self, sql: &mut Sql) {
        sql.push("(true");
        for (word, names) in &self.words {
            let like = pattern(word);
            sql.push(" AND (f.name ILIKE ").push_bind(like.clone())
                .push(" OR (f.family,f.data_owner) IN (SELECT family,data_owner FROM photo_labels WHERE caption ILIKE ")
                .push_bind(like).push(") OR f.id IN (SELECT file_id FROM photo_analysis WHERE words_search @@ plainto_tsquery('simple',")
                .push_bind(word.clone()).push("))");
            names.push(sql);
            sql.push(")");
        }
        sql.push(")");
    }

    pub fn candidates(&self, sql: &mut Sql, check_words: bool) {
        sql.push("SELECT f.id, coalesce(f.taken,f.created AT TIME ZONE 'UTC') AS moment,");
        if check_words {
            self.literal(sql);
        } else {
            sql.push("false");
        }
        sql.push(" AS exact, (false");
        self.mentioned.push(sql);
        sql.push(") AS mentioned,coalesce(features.vector_model=").push_bind(photo_vector::MODEL)
            .push(",false) AS prepared,features.words IS NOT NULL AS read, f.mime NOT LIKE 'video/%' AS still FROM files f LEFT JOIN photo_analysis features ON features.file_id=f.id ");
    }
}

pub(crate) struct Ranked {
    pub hits: Vec<(Uuid, &'static str)>,
    pub sense: Value,
}

impl Ranked {
    pub fn starting(&self) -> bool {
        self.sense["state"] == "starting"
    }
}

/// The input is in capture order. Keep it for missing features and for the literal fallback.
pub(crate) async fn rank(
    connection: &mut PgConnection,
    sql: &mut Sql,
    reply: Reply,
) -> Result<Ranked, ApiError> {
    let mut rows = sql.build().persistent(false).fetch(&mut *connection);
    let mut candidates = Vec::new();
    let mut vectors = Vec::new();
    let (mut read, mut total, mut prepared) = (0usize, 0usize, 0usize);
    while let Some(row) = rows.try_next().await? {
        if !row.try_get::<bool, _>("still")? {
            continue;
        }
        total += 1;
        read += usize::from(row.try_get::<bool, _>("read")?);
        let id: Uuid = row.try_get("id")?;
        let mentioned = row.try_get::<bool, _>("mentioned")?;
        let has_vector = row.try_get::<bool, _>("prepared")?;
        prepared += usize::from(has_vector);
        if row.try_get::<bool, _>("exact")? {
            continue;
        }
        if has_vector && reply.is_ok() {
            vectors.push(id);
        }
        if mentioned || has_vector {
            candidates.push((id, mentioned));
        }
    }
    drop(rows);
    let state = if prepared == total {
        "ready"
    } else {
        "partial"
    };
    let mut sense = json!({"searched":prepared,"of":total,"read":read,"state":state,"reason":null});
    let mut scores = HashMap::new();
    match reply {
        Err(Unavailable::Starting) => {
            sense["state"] = json!("starting");
            return Ok(Ranked {
                hits: vec![],
                sense,
            });
        }
        Err(reason) => {
            sense["state"] = json!("unavailable");
            sense["reason"] = json!(reason);
        }
        Ok(query) => {
            let q = photo_vector::query(&query);
            vectors.sort_unstable();
            // Bound each transfer, not the number of participants. Never retain the image vectors.
            for chunk in vectors.chunks(8192) {
                let mut rows=sqlx::query("SELECT file_id,vector FROM photo_analysis WHERE file_id=ANY($1) AND vector_model=$2 ORDER BY file_id")
                    .bind(chunk).bind(photo_vector::MODEL).fetch(&mut *connection);
                while let Some(row) = rows.try_next().await? {
                    let id: Uuid = row.try_get(0)?;
                    let bytes: &[u8] = row.try_get(1)?;
                    scores.insert(id, photo_vector::score(&q, bytes));
                }
            }
        }
    }
    let mut ranked: Vec<_> = candidates
        .into_iter()
        .filter_map(|(id, mentioned)| {
            let score = scores.get(&id).copied();
            (mentioned || score.is_some()).then_some((id, mentioned, score))
        })
        .collect();
    ranked.sort_by(|a, b| {
        b.1.cmp(&a.1).then_with(|| match (a.2, b.2) {
            (Some(x), Some(y)) => y.total_cmp(&x).then(a.0.cmp(&b.0)),
            (None, None) => std::cmp::Ordering::Equal,
            (Some(_), _) => std::cmp::Ordering::Less,
            (_, Some(_)) => std::cmp::Ordering::Greater,
        })
    });
    let hits = ranked
        .into_iter()
        .map(|(id, mentioned, _)| (id, if mentioned { "part" } else { "sense" }))
        .collect();
    Ok(Ranked { hits, sense })
}
