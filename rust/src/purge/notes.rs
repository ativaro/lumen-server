//! The trash of Notes. The row stays, emptied and marked `purged`, so that nothing that refers to it breaks and no
//! older copy comes back; its versions, its attachments no other note names and what proposals and runs kept of it go.
use super::{CHANGED, Entry, Found, Stays, Wanted, receipts};
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    file_upload::Owner,
};
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use std::collections::BTreeMap;
use uuid::Uuid;

pub const AREA: &str = "notes";

const NOT_HERS: &str = "„{0}“ kann nur endgültig löschen, wem es gehört.";
const APPROVED: &str = "„{0}“ ist für ein System freigegeben und bleibt im Papierkorb. Stelle die Notiz wieder her und nimm die Freigabe in Infrastruktur zurück.";

/// Who may, and what the note is still approved for: a task of a system (`infrastructure_guides`, as long as the app
/// still shows it) or a standing permission to run it.
const OF_SYSTEM: &str = "„{0}“ ist die Notiz eines Systems und bleibt im Papierkorb. Stelle die Notiz wieder her oder entferne das System in Infrastruktur.";

const STATE: &str = "SELECT d.id,
    coalesce(nullif(d.title,''),(SELECT title FROM note_versions WHERE document_id=d.id ORDER BY revision DESC LIMIT 1),'—'),
    concat_ws('|',d.revision,d.updated,d.data_owner),
    lumen_data_role(d.data_owner)='manager',
    EXISTS(SELECT 1 FROM infrastructure_guides g JOIN infrastructure_systems s ON s.id=g.system_id WHERE g.note_id=d.id AND s.connection_id IS NULL AND s.collection=d.collection
      AND EXISTS(SELECT 1 FROM regexp_split_to_table(d.body,'\n') line WHERE btrim(line,E' \t\r') LIKE '## %'
        AND s.name IN (SELECT btrim(n) FROM unnest(string_to_array(substr(btrim(line,E' \t\r'),4),',')) n)))
     OR EXISTS(SELECT 1 FROM infrastructure_standing t WHERE t.note_id=d.id AND t.revoked IS NULL AND t.until>now()),
    EXISTS(SELECT 1 FROM infrastructure_systems s WHERE s.note_id=d.id)
    FROM documents d WHERE d.kind='note' AND d.deleted AND d.purged IS NULL AND ($1::uuid[] IS NULL OR d.id=ANY($1))";

fn ids<'a>(named: impl Iterator<Item = &'a String>) -> Result<Vec<Uuid>, ApiError> {
    named.map(|id| id.parse().map_err(|_| invalid())).collect()
}

/// The owners of these notes that she manages, in one order.
async fn owners(
    tx: &mut RequestTransaction,
    notes: &[Uuid],
) -> Result<BTreeMap<String, Owner>, ApiError> {
    let rows = sqlx::query("SELECT DISTINCT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=ANY($1) AND lumen_data_role(data_owner)='manager'")
        .bind(notes)
        .fetch_all(tx.connection())
        .await?;
    rows.iter()
        .map(|row| Owner::row(row).map(|owner| (owner.sql(), owner)))
        .collect()
}

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    let chosen = (!wanted.all).then(|| ids(wanted.ids.iter())).transpose()?;
    let seen: Vec<(Uuid, String, String, bool, bool, bool)> = sqlx::query_as(STATE)
        .bind(&chosen)
        .fetch_all(tx.connection())
        .await?;
    let seen: Vec<Uuid> = seen.into_iter().map(|row| row.0).collect();
    // The order of `notes::change`: the owner's locks before the rows. A reader's rows cannot be locked at all.
    for owner in owners(tx, &seen).await?.values() {
        for key in [
            format!("memory-sync:{}", owner.key()),
            format!("note-sync:{}", owner.key()),
        ] {
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(key)
                .execute(tx.connection())
                .await?;
        }
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SELECT 1 FROM documents WHERE id=ANY($1) AND lumen_data_role(data_owner)='manager' ORDER BY id FOR UPDATE")
        .bind(&seen)
        .execute(tx.connection())
        .await?;
    let rows: Vec<(Uuid, String, String, bool, bool, bool)> = sqlx::query_as(STATE)
        .bind(&seen)
        .fetch_all(tx.connection())
        .await?;
    let mut found = Found::default();
    for (id, name, stamp, manages, approved, of_system) in rows {
        let id = id.to_string();
        match (manages, approved, of_system) {
            (true, false, false) => found.items.push(Entry { id, name, stamp }),
            _ => found.stays.push(Stays {
                id,
                name,
                reason: if !manages {
                    NOT_HERS
                } else if of_system {
                    OF_SYSTEM
                } else {
                    APPROVED
                },
            }),
        }
    }
    Ok(found)
}

/// The checksums these notes and their versions name, as attachments or in their text.
const ASSETS: &str = "WITH text(assets,body) AS (
      SELECT note_assets,body FROM documents WHERE id=ANY($1)
      UNION ALL SELECT note_assets,body FROM note_versions WHERE document_id=ANY($1))
    SELECT a->>'sha256' FROM text,jsonb_array_elements(assets) a
    UNION SELECT m[1] FROM text,regexp_matches(body,'attachments/([0-9a-f]{64})','g') m";

pub async fn remove(
    tx: &mut RequestTransaction,
    _kind: &str,
    found: &Found,
) -> Result<(), ApiError> {
    let notes = ids(found.items.iter().map(|e| &e.id))?;
    let owners = owners(tx, &notes).await?;
    let mut assets: Vec<(&Owner, Vec<String>)> = Vec::new();
    for (sql, owner) in &owners {
        let of: Vec<Uuid> = sqlx::query_scalar(
            "SELECT id FROM documents WHERE id=ANY($1) AND data_owner=$2::text::lumen_data_owner",
        )
        .bind(&notes)
        .bind(sql)
        .fetch_all(tx.connection())
        .await?;
        let named = sqlx::query_scalar(ASSETS)
            .bind(&of)
            .fetch_all(tx.connection())
            .await?;
        assets.push((owner, named));
    }
    sqlx::query("DELETE FROM note_versions WHERE document_id=ANY($1)")
        .bind(&notes)
        .execute(tx.connection())
        .await?;
    // The revision stays: conversations and steps compare it (`proposal_sources.rs`). The path holds the title.
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("UPDATE documents SET title='—',body='',note_assets='[]',memory_meta='{}',note_path=NULL,purged=now() WHERE id=ANY($1) AND deleted AND purged IS NULL RETURNING to_jsonb(documents)")
        .bind(&notes)
        .fetch_all(tx.connection())
        .await?;
    if rows.len() != found.items.len() {
        return Err(CHANGED);
    }
    sqlx::query("UPDATE proposals SET title='',body='',before='{}',memory_meta='{}',state=CASE WHEN state='pending' THEN 'revoked' ELSE state END WHERE document_id=ANY($1)")
        .bind(&notes)
        .execute(tx.connection())
        .await?;
    // An approval the app no longer shows (the note had left its collection) holds the note's commands.
    sqlx::query("DELETE FROM infrastructure_guides WHERE note_id=ANY($1)")
        .bind(&notes)
        .execute(tx.connection())
        .await?;
    for (owner, named) in assets {
        if named.is_empty() {
            continue;
        }
        // Only what no note and no version of this owner names any more; the object goes with its last row. What they
        // name is collected in one pass: a long used note has many large versions.
        sqlx::query("WITH kept AS MATERIALIZED (
              SELECT DISTINCT m[1] AS sha256 FROM (
                SELECT d.note_assets::text||' '||d.body AS text FROM documents d WHERE d.data_owner=$1::text::lumen_data_owner
                UNION ALL SELECT v.note_assets::text||' '||v.body FROM note_versions v JOIN documents d ON d.id=v.document_id WHERE d.data_owner=$1::text::lumen_data_owner
              ) t, regexp_matches(t.text,'[0-9a-f]{64}','g') m),
            gone AS (
              DELETE FROM files f WHERE f.purpose='note_asset' AND f.data_owner=$1::text::lumen_data_owner AND f.sha256=ANY($2)
               AND NOT EXISTS(SELECT 1 FROM kept k WHERE k.sha256=f.sha256)
              RETURNING f.id,f.storage_target,coalesce(f.storage_key,f.id::text) AS key)
            INSERT INTO storage_gc(target_id,key) SELECT storage_target,key FROM gone g
             WHERE NOT EXISTS(SELECT 1 FROM files f WHERE f.storage_target=g.storage_target AND coalesce(f.storage_key,f.id::text)=g.key AND f.id NOT IN (SELECT id FROM gone))
             ON CONFLICT DO NOTHING")
            .bind(owner.sql())
            .bind(named)
            .execute(tx.connection())
            .await?;
    }
    // Takes the note out of every search index and tells the devices.
    for SqlJson(row) in &rows {
        let uuid = |key: &str| row[key].as_str().and_then(|v| v.parse::<Uuid>().ok());
        let owner = Owner(
            uuid("owner_user_id").ok_or_else(invalid)?,
            uuid("owner_project_id"),
        );
        crate::notes::document_event(tx, &owner, "document.deleted", row, true).await?;
    }
    // Who shares it, and who saw it named in a chat.
    let people = sqlx::query_scalar("SELECT m.user_id FROM documents d,lumen_data_members(d.data_owner) m WHERE d.id=ANY($1)
         UNION SELECT m.user_id FROM chat_links l JOIN chat_members m ON m.chat_id=l.chat_id WHERE l.kind='note' AND l.resource_id=ANY($1)")
        .bind(&notes)
        .fetch_all(tx.connection())
        .await?;
    receipts::blank_shared(tx, &receipts::Who::notes(people), &notes).await
}
