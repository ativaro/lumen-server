//! Privileged derivative mutations are restricted to the already authenticated account.
use super::Database;
use super::{Error, RequestTransaction};
use crate::{
    document_index::{ACCOUNT_BUDGET, FILE_BUDGET, VERSION},
    document_source::capability,
    file_storage::Location,
    photo_producer::IN_LIBRARY,
    text_languages::Languages,
};
use serde_json::{Value, json};
use sqlx::{Postgres, Row, Transaction, types::Json};
use uuid::Uuid;

pub(crate) struct DocumentInput {
    pub(crate) row: Value,
    pub(crate) location: Location,
    pub(crate) resume: Option<Value>,
    pub(crate) offset: i32,
    /// A PDF indexed before fields were read gets a structure check in the usual worker.
    pub(crate) check_form: bool,
    /// What this preparation is read in, so that all its portions agree.
    pub(crate) languages: Languages,
}

// These formats gained running text, notes or faithful spacing across runs.
// Mark each new reading so old bookmarks cannot skip newly visible text.
const OFFICE_PARTS: &[&str] = &[
    "odt", "ods", "odp", "docx", "docm", "pptx", "pptm", "xlsx", "xlsm",
];

/// Preparations whose languages are no longer today's start over: an unfinished one at any change, a finished one when
/// a language joined and it has something to recognise (a picture, recognised words, pages without text, nothing at
/// all). One with nothing to recognise only takes today's list, so that it is not looked at again. The rows stay,
/// and with them the old words, until the new ones take their place (migration 492). `again`: a second reading, true
/// where the rows are of one reading (complete, ended early, or a second one that has nothing yet), which is then shown
/// until the second has its first portion.
/// Compared against today's every minute (`document_reread`), so a server that was set back and updated again reads
/// anew too.
///
/// PDFs with fields and old Office readings start over in this same pass, keeping the same publication rules.
/// `moved` takes a portion by preparation metadata alone; only the sections of those files are then read, each file's by its
/// key. As an `EXISTS` the planner may instead gather the files of all sections of everybody, at every look.
const REREAD: &str = r#"
WITH read_in AS MATERIALIZED (
 SELECT people, lumen_text_languages(people) AS now
 FROM (SELECT DISTINCT ARRAY[(data_owner).user_id, author_id] AS people FROM files) x
), moved AS MATERIALIZED (
 SELECT p.file_id, p.state, p.resume->>'format' AS format, p.error_code, r.now,
  changed
 FROM document_preparations p JOIN files f ON f.id=p.file_id
  JOIN read_in r ON r.people=ARRAY[(f.data_owner).user_id, f.author_id]
  CROSS JOIN LATERAL (SELECT p.resume->>'forms'='found' OR
    (p.resume->>'format'=ANY($3) AND p.resume->'parts' IS NULL) AS changed) changes
 WHERE p.reader=$1 AND (changed OR (coalesce(p.resume->>'languages','deu+eng')<>r.now
  AND (p.state IN ('queued','partial') OR p.state IN ('complete','failed','budget')
   AND NOT string_to_array(r.now,'+') <@ string_to_array(coalesce(p.resume->>'languages','deu+eng'),'+'))))
 LIMIT $2 FOR UPDATE OF p SKIP LOCKED
), judged AS MATERIALIZED (
 SELECT file_id, now, changed OR state IN ('queued','partial') OR format='image' OR error_code='no_content'
  OR (SELECT true FROM document_sections s WHERE s.file_id=m.file_id
   AND (jsonb_path_exists(s.payload, '$.blocks[*] ? (@.method == "ocr")')
    OR jsonb_path_exists(s.payload, '$.coverage.pages_without_text[0]')
    OR jsonb_path_exists(s.payload, '$.coverage.pages_unreadable[0]')) LIMIT 1) AS over
 FROM moved m
)
UPDATE document_preparations p SET
 state=CASE WHEN j.over THEN 'queued' ELSE p.state END,
 next_offset=CASE WHEN j.over THEN 0 ELSE p.next_offset END,
 bytes=CASE WHEN j.over THEN 0 ELSE p.bytes END,
 error_code=CASE WHEN j.over THEN NULL ELSE p.error_code END,
 updated=CASE WHEN j.over THEN now() ELSE p.updated END,
 resume=CASE WHEN j.over THEN (p.resume - 'late') || jsonb_build_object('bookmark', NULL, 'languages', j.now)
   || CASE WHEN p.resume->>'format'='pdf' THEN '{"forms":"current"}'::jsonb
           WHEN p.resume->>'format'=ANY($3) THEN '{"parts":true}'::jsonb ELSE '{}'::jsonb END
   || CASE WHEN p.state='queued' THEN '{}'::jsonb ELSE jsonb_build_object('again', CASE
    WHEN p.resume->'again' IS NULL THEN p.state<>'partial' ELSE p.next_offset=0 AND p.resume->'again'='true' END) END
  ELSE p.resume || jsonb_build_object('languages', j.now) END
FROM judged j WHERE p.file_id=j.file_id
"#;

/// How many of them one look takes: even where each holds `FILE_BUDGET`, well within the time a statement has.
const LOOK: i64 = 100;

async fn current(tx: &mut Transaction<'_, Postgres>, id: Uuid) -> Result<Option<Value>, Error> {
    Ok(sqlx::query_scalar::<_, Json<Value>>("SELECT to_jsonb(f) FROM files f JOIN users u ON u.id=(f.data_owner).user_id WHERE f.id=$1 AND f.current AND NOT f.trashed AND f.purpose='user' AND u.active AND NOT lumen_photo_contains(f.data_owner,f.folder_id) AND coalesce((SELECT enabled FROM document_preferences WHERE user_id=u.id),true) FOR SHARE OF f,u")
        .bind(id).fetch_optional(&mut **tx).await?.map(|v|v.0))
}

async fn owner_lock(tx: &mut Transaction<'_, Postgres>, row: &Value) -> Result<(), Error> {
    let owner = row["data_owner"]["user_id"]
        .as_str()
        .ok_or(Error::Database)?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("document-index:{owner}"))
        .execute(&mut **tx)
        .await?;
    Ok(())
}

async fn preparation(tx: &mut Transaction<'_, Postgres>, id: Uuid) -> Result<Option<Value>, Error> {
    Ok(sqlx::query_scalar::<_, Json<Value>>(
        "SELECT to_jsonb(p) FROM document_preparations p WHERE file_id=$1 FOR UPDATE",
    )
    .bind(id)
    .fetch_optional(&mut **tx)
    .await?
    .map(|v| v.0))
}

fn same_source(a: &Value, b: &Value) -> bool {
    ["version", "sha256", "size", "data_owner"]
        .iter()
        .all(|k| a[*k] == b[*k])
        && capability(a).format == capability(b).format
}

/// Missing on old PDFs only. A probe leaves the index and its bookmark intact.
/// Once a widget is found, wait for document_reread before continuing even a partial reading.
fn work(state: &Value) -> Option<bool> {
    let resume = &state["resume"];
    if resume["forms"] == "found"
        || (state["state"] == "partial"
            && resume["parts"].is_null()
            && resume["format"]
                .as_str()
                .is_some_and(|f| OFFICE_PARTS.contains(&f)))
    {
        return None;
    }
    if resume["format"] == "pdf" && resume["forms"].is_null() && state["state"] != "queued" {
        return Some(true);
    }
    matches!(state["state"].as_str(), Some("queued" | "partial")).then_some(false)
}

fn progress(row: &Value, format: &str, languages: &Languages, bookmark: Value) -> Value {
    let mut resume = json!({"format":format,"revision":row["revision"],"bookmark":bookmark,"languages":languages.as_str()});
    if format == "pdf" {
        resume["forms"] = json!("current");
    } else if OFFICE_PARTS.contains(&format) {
        resume["parts"] = json!(true);
    }
    resume
}

async fn refresh(
    tx: &mut Transaction<'_, Postgres>,
    id: Uuid,
    row: &Value,
) -> Result<Value, Error> {
    let reading = capability(row);
    let mut old = preparation(tx, id).await?;
    if old.as_ref().is_some_and(|p| {
        p["reader"] != VERSION
            || p["version"] != row["version"]
            || p["sha256"] != row["sha256"]
            || p["resume"]["format"] != reading.format
    }) {
        sqlx::query("DELETE FROM document_preparations WHERE file_id=$1")
            .bind(id)
            .execute(&mut **tx)
            .await?;
        old = None;
    }
    if let Some(mut old) = old {
        if old["resume"]["revision"] != row["revision"] {
            old["resume"]["revision"] = row["revision"].clone();
            sqlx::query("UPDATE document_preparations SET resume=$1 WHERE file_id=$2")
                .bind(Json(&old["resume"]))
                .bind(id)
                .execute(&mut **tx)
                .await?;
        }
        return Ok(old);
    }
    let languages = crate::text_languages::of_file(tx, row).await?;
    let p:Json<Value>=sqlx::query_scalar("INSERT INTO document_preparations AS p(file_id,version,sha256,reader,state,resume) VALUES($1,$2,$3,$4,$5,$6) RETURNING to_jsonb(p)")
        .bind(id).bind(row["version"].as_i64().ok_or(Error::Database)? as i32).bind(row["sha256"].as_str())
        .bind(VERSION).bind(if reading.supported {"queued"} else {"unsupported"})
        .bind(Json(progress(row, reading.format, &languages, Value::Null))).fetch_one(&mut **tx).await?;
    Ok(p.0)
}

impl Database {
    pub(crate) async fn pdf_processing_slot(
        &self,
    ) -> Result<Option<Transaction<'static, Postgres>>, Error> {
        let mut tx = self.transaction().await?;
        let allowed: bool = sqlx::query_scalar(
            "SELECT pg_try_advisory_xact_lock(hashtextextended('compose-pdf-worker',0))",
        )
        .fetch_one(&mut *tx)
        .await?;
        if !allowed {
            return Ok(None);
        }
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
            .execute(&mut *tx)
            .await?;
        Ok(Some(tx))
    }
    pub(crate) async fn document_input(
        &self,
        id: Uuid,
        offset: i32,
    ) -> Result<Option<DocumentInput>, Error> {
        let mut tx = self.transaction().await?;
        // Resolve the lock key before taking row locks, matching settings and publication order.
        let row: Option<Json<Value>> =
            sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1")
                .bind(id)
                .fetch_optional(&mut *tx)
                .await?;
        let Some(row) = row.map(|v| v.0) else {
            return Ok(None);
        };
        owner_lock(&mut tx, &row).await?;
        let Some(row) = current(&mut tx, id).await? else {
            return Ok(None);
        };
        let prior = preparation(&mut tx, id).await?;
        if prior.is_none() && offset != 0 {
            return Ok(None);
        }
        let state = refresh(&mut tx, id, &row).await?;
        let Some(check_form) = work(&state).filter(|_| state["next_offset"] == offset) else {
            tx.commit().await?;
            return Ok(None);
        };
        let target = row["storage_target"]
            .as_str()
            .ok_or(Error::Database)?
            .to_owned();
        let key = row["storage_key"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| id.to_string());
        let locator=sqlx::query("SELECT t.kind,t.checked_at IS NOT NULL AS checked,t.config_cipher,o.header FROM storage_targets t LEFT JOIN storage_objects o ON o.target_id=t.id AND o.key=$2 WHERE t.id=$1")
            .bind(&target).bind(&key).fetch_one(&mut *tx).await?;
        let location = Location {
            target,
            key,
            kind: locator.try_get("kind")?,
            checked: locator.try_get("checked")?,
            config: locator.try_get("config_cipher")?,
            header: locator.try_get("header")?,
        };
        let resume = state["resume"]
            .get("bookmark")
            .filter(|v| !v.is_null())
            .cloned();
        let languages = Languages::of_preparation(&state["resume"]);
        tx.commit().await?;
        Ok(Some(DocumentInput {
            row,
            location,
            resume,
            offset,
            check_form,
            languages,
        }))
    }

    async fn document_fence(
        &self,
        input: &DocumentInput,
    ) -> Result<Option<(Transaction<'static, Postgres>, Value, Value)>, Error> {
        let id: Uuid = input.row["id"]
            .as_str()
            .ok_or(Error::Database)?
            .parse()
            .map_err(|_| Error::Database)?;
        let mut tx = self.transaction().await?;
        owner_lock(&mut tx, &input.row).await?;
        let Some(row) = current(&mut tx, id).await? else {
            return Ok(None);
        };
        let Some(state) = preparation(&mut tx, id).await? else {
            return Ok(None);
        };
        if !same_source(&row, &input.row)
            || state["reader"] != VERSION
            || state["version"] != input.row["version"]
            || state["sha256"] != input.row["sha256"]
            || state["resume"]["format"] != capability(&row).format
            || state["next_offset"] != input.offset
            || Languages::of_preparation(&state["resume"]) != input.languages
            || work(&state) != Some(input.check_form)
        {
            return Ok(None);
        }
        Ok(Some((tx, row, state)))
    }

    pub(crate) async fn document_form_checked(
        &self,
        input: &DocumentInput,
        found: bool,
    ) -> Result<(), Error> {
        if let Some((mut tx, _, _)) = self.document_fence(input).await? {
            sqlx::query("UPDATE document_preparations SET resume=(resume-'late')||jsonb_build_object('forms',$2::text) WHERE file_id=$1::text::uuid")
                .bind(input.row["id"].as_str())
                .bind(if found { "found" } else { "current" })
                .execute(&mut *tx).await?;
            tx.commit().await?;
        }
        Ok(())
    }

    /// Whether a portion whose reading ran out of time is tried again: twice more. It waits at least ten minutes
    /// (`document_enqueue`), and the next publication starts the count anew.
    pub(crate) async fn document_again(&self, input: &DocumentInput) -> Result<bool, Error> {
        let Some((mut tx, _, _)) = self.document_fence(input).await? else {
            return Ok(false);
        };
        let again = sqlx::query("UPDATE document_preparations SET updated=now(),resume=jsonb_set(resume,'{late}',to_jsonb(coalesce((resume->>'late')::int,0)+1)) WHERE file_id=$1::text::uuid AND coalesce((resume->>'late')::int,0)<2")
            .bind(input.row["id"].as_str())
            .execute(&mut *tx)
            .await?
            .rows_affected()
            > 0;
        tx.commit().await?;
        Ok(again)
    }

    pub(crate) async fn document_failure(
        &self,
        input: &DocumentInput,
        code: &str,
        transient: bool,
    ) -> Result<(), Error> {
        if let Some((mut tx, _, _)) = self.document_fence(input).await? {
            sqlx::query("UPDATE document_preparations SET updated=now(),state=CASE WHEN $1 THEN state ELSE 'failed' END,error_code=CASE WHEN $1 THEN error_code ELSE $2 END WHERE file_id=$3::text::uuid")
                .bind(transient).bind(code).bind(input.row["id"].as_str()).execute(&mut *tx).await?;
            tx.commit().await?;
        }
        Ok(())
    }

    pub(crate) async fn document_publish(
        &self,
        input: &DocumentInput,
        mut value: Value,
    ) -> Result<bool, Error> {
        let bookmark = value
            .as_object_mut()
            .ok_or(Error::Database)?
            .remove("_resume")
            .unwrap_or(Value::Null);
        let size = serde_json::to_vec(&value)
            .map_err(|_| Error::Database)?
            .len() as i64;
        let Some((mut tx, row, state)) = self.document_fence(input).await? else {
            return Ok(false);
        };
        let used:i64=sqlx::query_scalar("SELECT coalesce(sum(p.bytes),0)::bigint FROM document_preparations p JOIN files f ON f.id=p.file_id WHERE (f.data_owner).user_id=$1::text::uuid")
            .bind(row["data_owner"]["user_id"].as_str()).fetch_one(&mut *tx).await?;
        if used + size > ACCOUNT_BUDGET
            || state["bytes"].as_i64().ok_or(Error::Database)? + size > FILE_BUDGET
        {
            sqlx::query("UPDATE document_preparations SET state='budget',error_code='index_budget',updated=now() WHERE file_id=$1::text::uuid").bind(row["id"].as_str()).execute(&mut *tx).await?;
            tx.commit().await?;
            return Ok(false);
        }
        let inserted=sqlx::query("INSERT INTO document_sections(file_id,offset_start,payload) VALUES($1::text::uuid,$2,$3) ON CONFLICT DO NOTHING")
            .bind(row["id"].as_str()).bind(input.offset).bind(Json(&value)).execute(&mut *tx).await?.rows_affected()>0;
        if inserted {
            let next = value["next_offset"]
                .as_i64()
                .map(|v| i32::try_from(v).map_err(|_| Error::Database))
                .transpose()?;
            let mut resume = progress(&row, capability(&row).format, &input.languages, bookmark);
            if next.is_some() && !state["resume"]["again"].is_null() {
                resume["again"] = state["resume"]["again"].clone();
            }
            sqlx::query("UPDATE document_preparations SET state=$1,next_offset=$2,resume=$3,bytes=bytes+$4,error_code=NULL,updated=now() WHERE file_id=$5::text::uuid")
                .bind(if next.is_none(){"complete"}else{"partial"}).bind(next.unwrap_or(input.offset))
                .bind(Json(resume))
                .bind(size).bind(row["id"].as_str()).execute(&mut *tx).await?;
        }
        tx.commit().await?;
        Ok(inserted)
    }

    /// Starts over what was read in other languages or without all its parts, a portion of the files at a
    /// time. `true` when the portion was full: more may be waiting.
    pub(crate) async fn document_reread(&self) -> Result<bool, Error> {
        let mut tx = self.transaction().await?;
        let looked = sqlx::query(REREAD)
            .bind(VERSION)
            .bind(LOOK)
            .bind(OFFICE_PARTS)
            .execute(&mut *tx)
            .await?
            .rows_affected();
        tx.commit().await?;
        Ok(looked == LOOK as u64)
    }

    /// Number enqueued and whether the look found any work (including files that
    /// only need their preparation metadata brought up to date).
    pub(crate) async fn document_enqueue(&self) -> Result<(u32, bool), Error> {
        let mut tx = self.transaction().await?;
        let locked: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(86249069)")
            .fetch_one(&mut *tx)
            .await?;
        if !locked {
            return Ok((0, false));
        }
        // It rests in proportion to what it takes (`Pace`), so an installation with very many files gets there too.
        sqlx::query("SET LOCAL statement_timeout='60s'")
            .execute(&mut *tx)
            .await?;
        sqlx::query(sqlx::AssertSqlSafe(format!("DELETE FROM document_preparations p WHERE NOT EXISTS(SELECT 1 FROM files f WHERE f.id=p.file_id AND f.current AND NOT f.trashed AND f.purpose='user' AND f.version=p.version AND f.sha256 IS NOT DISTINCT FROM p.sha256 AND ({IN_LIBRARY}) IS NOT TRUE) OR EXISTS(SELECT 1 FROM files f JOIN document_preferences c ON c.user_id=(f.data_owner).user_id WHERE f.id=p.file_id AND NOT c.enabled)"))).execute(&mut *tx).await?;
        let fresh:Vec<Json<Value>>=sqlx::query_scalar(sqlx::AssertSqlSafe(format!("SELECT to_jsonb(f) FROM files f JOIN users u ON u.id=(f.data_owner).user_id LEFT JOIN document_preparations p ON p.file_id=f.id LEFT JOIN document_preferences c ON c.user_id=u.id WHERE f.current AND NOT f.trashed AND f.purpose='user' AND u.active AND ({IN_LIBRARY}) IS NOT TRUE AND coalesce(c.enabled,true) AND (p.file_id IS NULL OR p.reader!=$1 OR p.resume->'revision' IS DISTINCT FROM to_jsonb(f.revision)) ORDER BY f.created,f.id LIMIT 20")))
            .bind(VERSION).fetch_all(&mut *tx).await?;
        let mut work = !fresh.is_empty();
        for Json(row) in fresh {
            owner_lock(&mut tx, &row).await?;
            let id: Uuid = row["id"]
                .as_str()
                .ok_or(Error::Database)?
                .parse()
                .map_err(|_| Error::Database)?;
            if let Some(row) = current(&mut tx, id).await? {
                refresh(&mut tx, id, &row).await?;
            }
        }
        // First readings before second ones, and with the first what a change of languages cut off halfway (`again`
        // false: not shown when opened). The next portion of a begun second reading goes ahead of those not begun: here,
        // as only 20 are looked at, and in the queue, which hands out the higher priority first.
        // Structure checks go with second readings; a first reading that is half way keeps its place among the first.
        // The source, consent, queue lock and publication fence are the same as for a normal portion, including its offset.
        let pending=sqlx::query(sqlx::AssertSqlSafe(format!("SELECT p.file_id,p.next_offset,CASE WHEN check_form AND p.state<>'partial' THEN -2
            WHEN p.resume->'again' IS NULL OR p.resume->'again'='false' THEN 0
            WHEN p.next_offset>0 THEN -1 ELSE -2 END AS priority
            FROM document_preparations p JOIN files f ON f.id=p.file_id JOIN users u ON u.id=(f.data_owner).user_id
            LEFT JOIN document_preferences c ON c.user_id=u.id
            CROSS JOIN LATERAL (SELECT p.resume->>'format'='pdf' AND p.resume->'forms' IS NULL
                AND p.state<>'queued' AS check_form) probe
            WHERE (p.state IN ('queued','partial') OR check_form) AND p.resume->>'forms' IS DISTINCT FROM 'found'
            AND p.reader=$1 AND u.active AND coalesce(c.enabled,true) AND f.current AND NOT f.trashed
            AND f.purpose='user' AND ({IN_LIBRARY}) IS NOT TRUE
            AND p.resume->'revision'=to_jsonb(f.revision) AND (p.resume->'late' IS NULL OR p.updated<now()-interval '10 minutes')
            ORDER BY priority DESC,p.updated,p.file_id FOR UPDATE OF p SKIP LOCKED LIMIT 20")))
            .bind(VERSION).fetch_all(&mut *tx).await?;
        // Also those whose portion is being read: the next one follows it.
        work |= !pending.is_empty();
        let mut count = 0;
        for row in pending {
            let id: Uuid = row.try_get("file_id")?;
            let offset: i32 = row.try_get("next_offset")?;
            let priority: i32 = row.try_get("priority")?;
            sqlx::query("SAVEPOINT document_enqueue")
                .execute(&mut *tx)
                .await?;
            let result=sqlx::query("SELECT unnest(procrastinate_defer_jobs_v1(ARRAY[ROW('document-previews','lumen.document.prepare',$3,NULL,$1,$2::jsonb,NULL)::procrastinate_job_to_defer_v1]))")
                .bind(format!("document:{id}:{VERSION}:{offset}")).bind(Json(json!({"file_id":id,"offset":offset}))).bind(priority).execute(&mut *tx).await;
            match result {
                Ok(_) => count += 1,
                Err(sqlx::Error::Database(error))
                    if error.code().as_deref() == Some("23505")
                        && error.constraint()
                            == Some("procrastinate_jobs_queueing_lock_idx_v1") =>
                {
                    sqlx::query("ROLLBACK TO SAVEPOINT document_enqueue")
                        .execute(&mut *tx)
                        .await?;
                }
                Err(error) => return Err(error.into()),
            }
            sqlx::query("RELEASE SAVEPOINT document_enqueue")
                .execute(&mut *tx)
                .await?;
        }
        tx.commit().await?;
        Ok((count, work))
    }
}

impl RequestTransaction {
    pub(crate) async fn clear_document_index(&mut self) -> Result<(), Error> {
        let actor = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("DELETE FROM document_preparations p USING files f WHERE p.file_id=f.id AND (f.data_owner).user_id=$1")
            .bind(actor).execute(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub(crate) async fn retry_document_index(&mut self) -> Result<(), Error> {
        let actor = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("UPDATE document_preparations p SET state='partial',error_code=NULL,resume=p.resume-'late',updated=now() FROM files f WHERE p.file_id=f.id AND (f.data_owner).user_id=$1 AND p.state IN ('failed','budget')")
            .bind(actor).execute(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }
}
