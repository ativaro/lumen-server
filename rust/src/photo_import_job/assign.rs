//! Publish by transferring the storage key. No second write of an original.
use super::{pairing::Group, parts::Delivery};
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    file_upload::{self, Owner},
    photo_import_copy::{CHANGED, id},
    photo_publish,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json;
use std::{
    collections::{BTreeMap, HashSet},
    time::Instant,
};
use uuid::Uuid;

pub(crate) const ORPHAN: &str = "Das zugehörige Bild fehlt in diesem Import.";

/// Where an assignment that gave its photo place back goes on.
#[derive(Default, Serialize, Deserialize)]
struct Place {
    /// The first position of the last picture done: they are taken in this order.
    after: Option<i32>,
    /// The album files used so far: whether one has taken a picture, or only met pictures with albums of their own.
    albums: BTreeMap<i32, bool>,
}

async fn album(
    tx: &mut RequestTransaction,
    owner: &Owner,
    album: Uuid,
    family: Uuid,
    file: Uuid,
) -> Result<(), ApiError> {
    let inserted=sqlx::query("INSERT INTO photo_album_items(album_id,data_owner,family,source_id) VALUES($1,$2::text::lumen_data_owner,$3,$4) ON CONFLICT DO NOTHING")
        .bind(album).bind(owner.sql()).bind(family).bind(file).execute(tx.connection()).await?.rows_affected();
    if inserted > 0 {
        sqlx::query("UPDATE photo_albums SET revision=revision+1 WHERE id=$1")
            .bind(album)
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

async fn supplement(
    tx: &mut RequestTransaction,
    owner: &Owner,
    family: Uuid,
    facts: &Value,
    notices: &mut Vec<&str>,
) -> Result<bool, ApiError> {
    let mut added = false;
    if let Some(caption) = facts["description"]
        .as_str()
        .filter(|v| !v.trim().is_empty())
    {
        if caption.chars().count() > 5000 {
            notices.push("Beschreibung zu lang.");
        } else {
            let changed=sqlx::query("INSERT INTO photo_labels(family,data_owner,caption) VALUES($1,$2::text::lumen_data_owner,$3)
                ON CONFLICT(family) DO UPDATE SET caption=excluded.caption,revision=photo_labels.revision+1,updated=now() WHERE photo_labels.caption=''")
                .bind(family).bind(owner.sql()).bind(caption).execute(tx.connection()).await?.rows_affected();
            if changed == 0 {
                notices.push("Vorhandene Beschreibung behalten.");
            }
            added = changed > 0;
        }
    }
    if facts["favorited"] == true {
        added |= sqlx::query("INSERT INTO file_favorites(user_id,family,data_owner) VALUES(lumen_uid(),$1,$2::text::lumen_data_owner) ON CONFLICT DO NOTHING")
            .bind(family).bind(owner.sql()).execute(tx.connection()).await?.rows_affected() > 0;
    }
    if facts["archived"] == true {
        notices.push("Archivstatus nicht übernommen.");
    }
    if facts.get("people").is_some() {
        notices.push("Personennamen nicht übernommen.");
    }
    Ok(added)
}

/// The photo Lumen has, compared with what its row says of it: a delivered copy is dropped only for a whole one.
async fn intact(tx: &mut RequestTransaction, found: &Value) -> Result<(), ApiError> {
    let location = tx.file_storage(id(found, "id")?).await?;
    let original = crate::file_storage::Object::open(location).await?;
    crate::file_copy::verified(original, found, None, false).await?;
    Ok(())
}

impl Delivery<'_> {
    /// `true` when the photo place went to who waits for it before every picture was assigned.
    pub async fn assign(&self) -> Result<bool, ApiError> {
        let mut tx = self.transaction().await?;
        let (ready,place):(bool,Option<Json<Place>>)=sqlx::query_as("SELECT partial_task IS NOT DISTINCT FROM $2 OR lumen_import_short(id)=0 AND NOT EXISTS(SELECT FROM photo_import_parts WHERE import_id=$1 AND NOT processed),resume FROM photo_imports WHERE id=$1")
        .bind(self.import).bind(id(self.task,"id")?).fetch_one(tx.connection()).await?;
        // Only what arrived or still waits is looked at: what was assigned stays as the person has it since.
        let waiting: Vec<(i32, bool)> = sqlx::query_as("SELECT position,error='' FROM photo_import_items WHERE import_id=$1 AND state='pending'")
            .bind(self.import).fetch_all(tx.connection()).await?;
        tx.commit().await?;
        // A run that goes on from a kept place ends it, even with nothing new left.
        if !ready || place.is_none() && !waiting.iter().any(|(_, new)| *new) {
            return Ok(false);
        }
        let pending: HashSet<i32> = waiting.into_iter().map(|(position, _)| position).collect();
        let mut place = place.map_or_else(Place::default, |kept| kept.0);
        let mut heartbeat = Instant::now();
        let began = Instant::now();
        let (groups, orphans) = self.groups().await?;
        // Every turn reads the whole delivery first. It then works at least that long before it gives way, so that a
        // large one still moves while photo work keeps waiting.
        let grouped = began.elapsed();
        let turn = Instant::now();
        for group in groups {
            let first = group.media[0];
            if place.after.is_some_and(|done| first <= done) {
                continue;
            }
            let notes = group.notes.iter().chain(&group.unclear);
            let mut positions = group.media.iter().chain(notes).chain(group.albums.keys());
            if !positions.any(|position| pending.contains(position)) {
                continue;
            }
            if heartbeat.elapsed().as_secs() >= 2 {
                super::check(
                    self.db,
                    self.task,
                    None,
                    Some("Fotoimport: Angaben werden zugeordnet …"),
                )
                .await?;
                heartbeat = Instant::now();
            }
            for (position, took) in self.publish(group, &pending).await? {
                *place.albums.entry(position).or_default() |= took;
            }
            if turn.elapsed() >= grouped && super::awaited(self.db, self.task).await? {
                place.after = Some(first);
                let mut tx = self.transaction().await?;
                sqlx::query("UPDATE photo_imports SET resume=$2 WHERE id=$1")
                    .bind(self.import)
                    .bind(Json(&place))
                    .execute(tx.connection())
                    .await?;
                tx.commit().await?;
                return Ok(true);
            }
        }
        let mut tx = self.transaction().await?;
        // An album's file counts as taken over once all its pictures are in it: a run that ends early does them again.
        let (positions, took): (Vec<i32>, Vec<bool>) = place.albums.into_iter().unzip();
        sqlx::query("UPDATE photo_import_items SET state=CASE WHEN took THEN 'imported' ELSE 'duplicate' END,error='',
            notice=CASE WHEN took THEN '' ELSE 'Vorhandene Alben behalten.' END FROM unnest($2::int[],$3::bool[]) used(at,took)
            WHERE import_id=$1 AND position=at AND state='pending'")
            .bind(self.import).bind(positions).bind(took).execute(tx.connection()).await?;
        sqlx::query("UPDATE photo_import_items SET error=$3 WHERE import_id=$1 AND position=ANY($2) AND role='note' AND state='pending' AND error=''")
            .bind(self.import).bind(orphans).bind(ORPHAN).execute(tx.connection()).await?;
        sqlx::query("UPDATE photo_import_items SET error=CASE role WHEN 'album' THEN $2 ELSE 'Keine eindeutige Zuordnung.' END WHERE import_id=$1 AND role IN ('album','note') AND state='pending' AND error=''")
            .bind(self.import).bind("Kein Foto in dieses Album übernommen.").execute(tx.connection()).await?;
        // Albums are told apart by their titles alone: two folders of one title became one album, and that is said.
        sqlx::query("UPDATE photo_import_items SET notice=concat_ws(' ',nullif(notice,''),$2::text) WHERE import_id=$1 AND role='album' AND strpos(notice,$2)=0
            AND btrim(facts->>'title') IN (SELECT btrim(facts->>'title') FROM photo_import_items WHERE import_id=$1 AND role='album' AND facts IS NOT NULL
                GROUP BY 1 HAVING count(DISTINCT regexp_replace(path,'/[^/]*$',''))>1)")
            .bind(self.import).bind("Alben mit gleichem Titel wurden zusammengelegt.").execute(tx.connection()).await?;
        sqlx::query("UPDATE photo_imports SET resume=NULL WHERE id=$1")
            .bind(self.import)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        Ok(false)
    }

    /// The album files this group used, and whether they took its picture.
    async fn publish(
        &self,
        group: Group,
        pending: &HashSet<i32>,
    ) -> Result<Vec<(i32, bool)>, ApiError> {
        let owner = photo_publish::owner(self.task)?;
        let mut tx = self.transaction().await?;
        let (folder, chosen): (Uuid, Option<Uuid>) =
            sqlx::query_as("SELECT folder_id,album_id FROM photo_imports WHERE id=$1")
                .bind(self.import)
                .fetch_one(tx.connection())
                .await?;
        let chosen = crate::photo_import::existing_album(&mut tx, chosen).await?;
        let Json(first)=sqlx::query_scalar::<_,Json<Value>>("SELECT to_jsonb(i) FROM photo_import_items i WHERE import_id=$1 AND position=ANY($2) ORDER BY staged IS NULL,position LIMIT 1 FOR UPDATE")
        .bind(self.import).bind(&group.media).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?;
        // The row that carries the original is not always the first of the group.
        let original = first["position"].as_i64().ok_or(CHANGED)? as i32;
        let size = first["size"].as_i64().ok_or(CHANGED)?;
        let sha = first["sha256"].as_str().ok_or(CHANGED)?;
        let staged = first["staged"].as_str();
        let mut notices = Vec::new();
        let fresh = group
            .media
            .iter()
            .any(|position| pending.contains(position));
        // A living note counts before one marked as deleted, then a whole one before what is left of a skipped one. The same
        // note once more says nothing new.
        let best:Vec<(Json<Value>,bool)>=sqlx::query_as("SELECT facts,bool_and(state='pending') FROM (SELECT facts,state,rank() OVER(ORDER BY coalesce(facts->'trashed'='true',false),state='skipped') AS best
            FROM photo_import_items WHERE import_id=$1 AND position=ANY($2) AND facts IS NOT NULL) ranked WHERE best=1 GROUP BY facts LIMIT 2")
        .bind(self.import).bind(&group.notes).fetch_all(tx.connection()).await?;
        let arrived = !best.is_empty() && best.iter().all(|note| note.1);
        let notes: Vec<Value> = best.into_iter().map(|note| note.0.0).collect();
        let marked = notes.iter().any(|n| n["trashed"] == true);
        // Living ones first: the two rows never hide one behind the trash.
        let mut old:Vec<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE owner_user_id=$1 AND owner_project_id IS NOT DISTINCT FROM $2 AND size=$3 AND sha256=$4 AND current AND purpose='user' AND mime=ANY($5) AND folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) ORDER BY trashed,created,id LIMIT 2 FOR SHARE")
        .bind(owner.0).bind(owner.1).bind(size).bind(sha).bind(crate::photo_catalog::mimes()).fetch_all(tx.connection()).await?;
        let trashed = old.first().is_some_and(|f| f["trashed"] == true);
        old.retain(|f| f["trashed"] != true);
        // A photo that is alive in Lumen counts before the export's trash, Lumen's own and a deletion long ago.
        let skip = if !old.is_empty() {
            None
        } else if marked {
            Some("Im Export als gelöscht markiert, nicht übernommen.")
        } else if trashed {
            Some("Dieses Foto liegt im Papierkorb.")
        } else if crate::photo_import_copy::excluded(&mut tx, &owner, sha, size).await? {
            Some("Dieses Foto wurde endgültig gelöscht.")
        } else if staged.is_none() {
            Some("Das Original ist nicht mehr verfügbar.")
        } else {
            None
        };
        if let Some(reason) = skip {
            if let Some(key) = staged {
                tx.retire_photo_previous(self.target, key).await?;
            }
            let mut positions = group.media;
            positions.extend(group.notes);
            positions.extend(group.unclear);
            // Of what a note says only what pairs it again stays: its picture's name and the trash mark.
            sqlx::query("UPDATE photo_import_items SET state='skipped',staged=NULL,error=$3,facts=CASE WHEN facts IS NULL THEN NULL ELSE jsonb_strip_nulls(jsonb_build_object('title',facts->'title','trashed',facts->'trashed')) END WHERE import_id=$1 AND position=ANY($2) AND state='pending'")
                .bind(self.import).bind(positions).bind(reason).execute(tx.connection()).await?;
            tx.commit().await?;
            return Ok(Vec::new());
        }
        // What stays open keeps its delivered copy and says why; the other pictures go on. „Bereits vorhanden“ is said
        // only of an original that was compared: the person may delete her export on the strength of it.
        let mut held =
            (old.len() > 1).then_some("Mehrere vorhandene Originale. Keine eindeutige Zuordnung.");
        if let (None, [Json(found)], true) = (held, old.as_slice(), fresh) {
            match intact(&mut tx, found).await {
                Ok(()) => {
                    if let Some(key) = staged {
                        tx.retire_photo_previous(self.target, key).await?;
                    }
                }
                Err(error) => held = Some(error.1),
            }
        }
        if let Some(reason) = held {
            let mut positions = group.media;
            positions.extend(group.notes);
            sqlx::query("UPDATE photo_import_items SET error=$3 WHERE import_id=$1 AND position=ANY($2) AND state='pending'")
                .bind(self.import).bind(positions).bind(reason).execute(tx.connection()).await?;
            tx.commit().await?;
            return Ok(Vec::new());
        }
        let (file, family, new) = if let Some(Json(found)) = old.first() {
            (id(found, "id")?, id(found, "family")?, false)
        } else {
            let name = file_upload::filename(first["path"].as_str().ok_or(CHANGED)?)?;
            let name = file_upload::free_name(&mut tx, &owner, Some(folder), &name).await?;
            let file = Uuid::new_v4();
            sqlx::query(
                "UPDATE photo_import_items SET staged=NULL WHERE import_id=$1 AND position=$2",
            )
            .bind(self.import)
            .bind(original)
            .execute(tx.connection())
            .await?;
            tx.upload_quota(&owner, size as u64, file_upload::quota()?)
                .await?;
            sqlx::query("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,folder_id,storage_target,storage_key) VALUES($1,$2::text::lumen_data_owner,lumen_uid(),$3,$4,$5,$6,$1,$7,$8,$9)")
            .bind(file).bind(owner.sql()).bind(name).bind(first["mime"].as_str()).bind(size).bind(sha).bind(folder).bind(self.target).bind(staged.ok_or_else(invalid)?).execute(tx.connection()).await?;
            crate::drive_edit::event(&mut tx, &owner, "file.created", json!({"id":file})).await?;
            (file, file, true)
        };
        // A note says its part once: applied again it would bring back what the person removed since.
        let clear = notes.len() == 1 && !group.ambiguous;
        let facts = if notes.len() > 1 || group.ambiguous {
            notices.push("Keine eindeutige Zuordnung.");
            Value::Null
        } else if let Some(note) = notes.first() {
            if arrived || new {
                note.clone()
            } else {
                Value::Null
            }
        } else {
            Value::Null
        };
        if marked && !new {
            notices.push("Im Export als gelöscht markiert.");
        }
        let mut added = supplement(&mut tx, &owner, family, &facts, &mut notices).await?;
        // Told of a picture once, an album is not told again: what the person changed since stays. Whether the picture had
        // albums of its own is asked before the first of this delivery.
        let (assigned, kept, mut offered): (bool, bool, Vec<Uuid>) = sqlx::query_as("SELECT coalesce(bool_or(offered IS NOT NULL),false),coalesce(bool_or(kept),false),
            coalesce(array_agg(DISTINCT album) FILTER(WHERE album IS NOT NULL),'{}') FROM photo_import_items LEFT JOIN LATERAL unnest(offered) album ON true WHERE import_id=$1 AND position=ANY($2) AND NOT $3")
            .bind(self.import).bind(&group.media).bind(new).fetch_one(tx.connection()).await?;
        let kept = kept
            || !assigned
                && sqlx::query_scalar(
                    "SELECT EXISTS(SELECT FROM photo_album_items WHERE family=$1)",
                )
                .bind(family)
                .fetch_one(tx.connection())
                .await?;
        if let Some(target) = chosen.filter(|_| fresh && !assigned) {
            if kept {
                notices.push("Vorhandene Alben behalten.");
            } else {
                album(&mut tx, &owner, target, family, file).await?;
                offered.push(target);
            }
        }
        let mut applied = Vec::new();
        for (&pos, title) in &group.albums {
            if !(fresh || pending.contains(&pos)) {
                continue;
            }
            let title = title.trim();
            if title.is_empty() || title.chars().count() > 200 {
                notices.push("Albumname ungültig.");
                continue;
            }
            let key = Uuid::new_v5(
                &owner.0,
                format!("photo-album:{}:{title}", owner.key()).as_bytes(),
            );
            if offered.contains(&key) {
                applied.push((pos, true));
                continue;
            }
            let existing:Vec<Uuid>=sqlx::query_scalar("SELECT id FROM photo_albums WHERE data_owner=$1::text::lumen_data_owner AND (title=$2 OR id=$3) LIMIT 2")
            .bind(owner.sql()).bind(title).bind(key).fetch_all(tx.connection()).await?;
            if existing.len() > 1 {
                notices.push("Keine eindeutige Zuordnung.");
                continue;
            }
            let target = existing.first().copied().unwrap_or(key);
            if kept {
                let member: bool = sqlx::query_scalar(
                    "SELECT EXISTS(SELECT FROM photo_album_items WHERE family=$1 AND album_id=$2)",
                )
                .bind(family)
                .bind(target)
                .fetch_one(tx.connection())
                .await?;
                if !member {
                    notices.push("Vorhandene Alben behalten.");
                    applied.push((pos, false));
                    continue;
                }
            }
            // The chosen album may bear this title: it has been offered already.
            if !offered.contains(&target) {
                if existing.is_empty() {
                    sqlx::query("INSERT INTO photo_albums(id,data_owner,title) VALUES($1,$2::text::lumen_data_owner,$3)").bind(target).bind(owner.sql()).bind(title).execute(tx.connection()).await?;
                }
                album(&mut tx, &owner, target, family, file).await?;
            }
            offered.push(key);
            applied.push((pos, true));
        }
        let said = (!facts.is_null()).then_some(Json(&facts));
        sqlx::query("UPDATE photo_import_items SET state=CASE WHEN state='imported' OR ($3 AND position=$4) THEN 'imported' ELSE 'duplicate' END,staged=NULL,file_id=$5,
         notice=CASE WHEN state='pending' OR $7 THEN $6 ELSE notice END,error=CASE WHEN state='pending' THEN '' ELSE error END,
         facts=coalesce($8,facts),kept=$9,offered=$10 WHERE import_id=$1 AND position=ANY($2) AND state IN ('pending','imported','duplicate')")
        .bind(self.import).bind(&group.media).bind(new).bind(original).bind(file).bind(notices.join(" ")).bind(arrived).bind(said).bind(kept).bind(offered).execute(tx.connection()).await?;
        // A photo made from the note takes it as a whole; one that was there takes what it lacked.
        if !new && !facts.is_null() {
            added |= crate::photo_capture::supplement(&mut tx, file, &facts).await?;
        }
        // Notes belong to their photo: deleting or locking it takes what they say with it.
        let state = clear.then_some(if !facts.is_null() && (new || added) {
            "imported"
        } else {
            "duplicate"
        });
        sqlx::query("UPDATE photo_import_items SET file_id=$3,state=CASE WHEN state='pending' THEN coalesce($4::text,state) ELSE state END,
         notice=CASE WHEN state='pending' THEN $5 ELSE notice END,error=CASE WHEN state='pending' AND $4::text IS NOT NULL THEN '' ELSE error END
         WHERE import_id=$1 AND position=ANY($2) AND state<>'skipped'")
        .bind(self.import).bind(&group.notes).bind(file).bind(state).bind(if state == Some("duplicate") { notices.join(" ") } else { String::new() }).execute(tx.connection()).await?;
        sqlx::query("UPDATE photo_import_items SET file_id=$3 WHERE import_id=$1 AND position=ANY($2) AND state<>'skipped'")
            .bind(self.import).bind(&group.unclear).bind(file).execute(tx.connection()).await?;
        tx.commit().await?;
        Ok(applied)
    }
}
