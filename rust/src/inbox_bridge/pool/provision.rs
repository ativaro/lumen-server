//! Local operator interface. No identity, address, or endpoint from the browser.
use super::*;

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "lowercase", deny_unknown_fields)]
enum Operation {
    Poll { expires: i64 },
    Blocked { id: Uuid },
    Publish { slot: Box<Slot> },
}
fn apply(op: Operation) -> Result<Value, ApiError> {
    let rows = profiles()?;
    let mut slots = inventory()?;
    let orders = reservations()?;
    let missing = orders
        .iter()
        .filter(|o| {
            !rows.iter().any(|p| p.owner == o.owner || p.id == o.id)
                && !slots.iter().any(|s| s.id == o.id)
        })
        .map(|p| p.id)
        .collect::<Vec<_>>();
    match op {
        Operation::Poll { expires } => {
            persist("operator", expires.to_string().as_bytes())?;
            Ok(json!({"pending":missing}))
        }
        Operation::Blocked { id } => {
            if !missing.contains(&id) {
                return Err(UNAVAILABLE);
            }
            persist(&format!("blocked-{id}"), b"1")?;
            Ok(json!({"blocked":true}))
        }
        Operation::Publish { slot } => {
            if let Some(existing) = slots.iter().find(|s| s.id == slot.id) {
                if existing != slot.as_ref() {
                    return Err(UNAVAILABLE);
                }
            } else {
                if !missing.contains(&slot.id) {
                    return Err(UNAVAILABLE);
                }
                slot.tls()?;
                slots.push(*slot);
                validate_inventory(&slots)?;
                persist(
                    "pool.json",
                    &serde_json::to_vec(&slots).map_err(|_| UNAVAILABLE)?,
                )?;
            }
            Ok(json!({"published":true}))
        }
    }
}
pub(crate) async fn command() -> Result<(), Box<dyn std::error::Error>> {
    let op: Operation =
        serde_json::from_reader(std::io::stdin()).map_err(|_| "Invalid provisioning action")?;
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL")?,
        &std::env::var("LUMEN_ORIGIN")?,
    )
    .await
    .map_err(|_| "Database unavailable")?;
    let mut tx = db
        .worker_transaction()
        .await
        .map_err(|_| "Database unavailable")?;
    sqlx::query(LOCK).execute(&mut *tx).await?;
    let reply = apply(op).map_err(|_| "Provisioning refused")?;
    tx.commit().await?;
    db.close().await;
    println!("{reply}");
    Ok(())
}
