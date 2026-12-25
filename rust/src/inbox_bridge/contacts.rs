//! A complete CardDAV snapshot also feeds the existing recipient lookup.
use super::*;
use crate::calendar_dav::contacts::{Card, Change};
use axum::extract::Path;
use sqlx::types::Json as SqlJson;
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    change: Option<Change>,
}
#[derive(PartialEq)]
struct Link {
    profile: Profile,
    mail_revision: Value,
    config: Value,
    target: Value,
    scan: Option<Uuid>,
}

async fn link(tx: &mut RequestTransaction, id: Uuid, edit: bool) -> Result<Link, ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    if edit {
        crate::task_approvals::needs_key(tx).await?;
    }
    let (row, _) = crate::mail_folders::account(tx, id, false).await?;
    let profile = binding(&row)?;
    if profile.owner != tx.session.id {
        return Err(MANAGED);
    }
    let cal = calendar_accounts::owned(tx, id).await?;
    let config = calendar_config(&profile, &cal)?;
    let target = calendar_accounts::target(tx, profile.dav_target).await?;
    let scan = sqlx::query_scalar::<_, Option<Uuid>>(
        "SELECT complete_id FROM inbox_contact_sources WHERE account_id=$1",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .flatten();
    Ok(Link {
        profile,
        mail_revision: row["revision"].clone(),
        config,
        target,
        scan,
    })
}
async fn cache(
    tx: &mut RequestTransaction,
    id: Uuid,
    p: &Profile,
    entries: &[Card],
) -> Result<(), ApiError> {
    let scan = Uuid::new_v4();
    let cfg =
        crate::service_config::encrypt(&json!({"bridge":p.id,"account_id":id,"user_id":p.owner}))?;
    let (ids, values): (Vec<_>, Vec<_>) = entries
        .iter()
        .filter_map(|c| c.suggestion().map(|v| (c.id(id), SqlJson(v))))
        .unzip();
    sqlx::query("INSERT INTO inbox_contact_sources(account_id,user_id,config_cipher,scan_id,complete_id,synced,scanned,pages) VALUES($1,lumen_uid(),$2,$3,$3,now(),$4,1) ON CONFLICT(account_id) DO UPDATE SET complete_id=$3,scan_id=$3,synced=now(),scanned=$4,revision=inbox_contact_sources.revision+1")
 .bind(id).bind(cfg).bind(scan).bind(i32::try_from(entries.len()).map_err(|_| invalid())?).execute(tx.connection()).await?;
    sqlx::query("DELETE FROM inbox_provider_contacts WHERE account_id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    sqlx::query("INSERT INTO inbox_provider_contacts(id,account_id,user_id,scan_id,payload) SELECT entry_id,$3,lumen_uid(),$4,payload FROM unnest($1::uuid[],$2::jsonb[]) AS e(entry_id,payload)")
 .bind(ids).bind(values).bind(id).bind(scan).execute(tx.connection()).await?;
    Ok(())
}

pub(crate) async fn sync(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _) = crate::notes::input(
        &db,
        request,
        100000,
        Some(crate::access::Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    let body: Input = serde_json::from_value(value).map_err(|_| invalid())?;
    let edit = body.change.is_some();
    let _permit = crate::mail_folders::PROVIDER_IO
        .acquire()
        .await
        .map_err(|_| UNAVAILABLE)?;
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST).await?;
    let original = link(&mut tx, id, edit).await?;
    tx.commit().await?;
    let client = Client::new(&original.target, &original.config).await?;
    let book = client.addressbook(&original.profile.contacts_path).await?;
    let mut cards = book.cards().await?;
    if let Some(change) = body.change {
        let mut check = calendar_shared::begin(&db, &headers, &Method::POST).await?;
        if link(&mut check, id, true).await? != original {
            return Err(MANAGED);
        }
        check.commit().await?;
        cards = book.save_card(id, &cards, change).await?;
    }
    let mut tx = calendar_shared::begin(&db, &headers, &Method::POST).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("mail-account-edit:{id}"))
        .execute(tx.connection())
        .await?;
    if link(&mut tx, id, false).await? != original {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Adressbuch in der Zwischenzeit aktualisiert. Bitte neu abrufen.",
        ));
    }
    cache(&mut tx, id, &original.profile, &cards).await?;
    tx.commit().await?;
    Ok(Json(Value::Array(
        cards.iter().map(|c| c.public(id)).collect(),
    )))
}
