//! Only the open administration page changes the address list. The update service
//! remembers the creation time, so a manually replaced address stays its owner's.
use super::*;
use serde::{Deserialize, Serialize};

const SILENT: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Der Update-Dienst antwortet gerade nicht. Die Seite versucht es weiter.",
);

#[derive(Deserialize, Serialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Command {
    Sync {},
    Enable {
        provider: String,
        revision: u64,
        #[serde(default)]
        key: String,
        #[serde(default)]
        management: String,
    },
    Disable {
        provider: String,
        revision: u64,
    },
    Forget {
        provider: String,
        revision: u64,
    },
}

#[derive(Deserialize, Serialize, PartialEq)]
struct Registration {
    address: String,
    created: i64,
}

#[derive(Deserialize, Serialize)]
struct Provider {
    id: String,
    revision: u64,
    state: String,
    bytes: u64,
    #[serde(default)]
    https_required: bool,
    download: Option<bool>,
    management: String,
    retained: bool,
    address: String,
    #[serde(skip_serializing)]
    registration: Option<Registration>,
}
#[derive(Deserialize)]
struct Status {
    providers: Vec<Provider>,
    cluster: bool,
}

async fn service(request: Value) -> Result<Status, ApiError> {
    let result =
        crate::server_updates::exchange(json!({"action":"remote","request":request})).await?;
    serde_json::from_value(result).map_err(|_| CHANGED)
}

/// Left over from before an update: it answers its ordinary state, is not about to replace itself and does not say
/// that it knows private access.
async fn outdated() -> bool {
    crate::server_updates::exchange(json!({"action":"status"}))
        .await
        .is_ok_and(|s| {
            s["remote"] != true && !matches!(s["phase"].as_str(), Some("opening" | "renewing"))
        })
}

async fn stamp(tx: &mut RequestTransaction, address: &str) -> Result<Option<i64>, ApiError> {
    Ok(sqlx::query_scalar("SELECT (extract(epoch FROM created)*1000000)::bigint FROM server_addresses WHERE address=$1")
        .bind(address).fetch_optional(tx.connection()).await?)
}

async fn reconcile(
    db: &Database,
    tx: &mut RequestTransaction,
    here: &str,
    p: &mut Provider,
) -> Result<(), ApiError> {
    if !matches!(
        p.state.as_str(),
        "online" | "off" | "stopping" | "failed" | "login"
    ) {
        return Ok(());
    }
    let mut changed = false;
    let address = if p.state == "online" {
        let Some(url) = normalized(&p.address).ok().filter(|url| {
            url.starts_with("https://") && !ip_address(url) && db.eligible(url) && url == &p.address
        }) else {
            // Keep both controls usable even if the provider reports a reserved name.
            p.state = "address".into();
            p.address.clear();
            return Ok(());
        };
        Some(url)
    } else {
        None
    };
    if let Some(old) = &p.registration
        && stamp(tx, &old.address).await? == Some(old.created)
    {
        if address.as_ref() == Some(&old.address) {
            return Ok(());
        }
        apply(
            db,
            tx,
            here,
            Edit {
                action: "remove".into(),
                address: old.address.clone(),
            },
        )
        .await?;
        changed = true;
    }
    let registration = if let Some(address) = address
        && address != db.origin()
        && stamp(tx, &address).await?.is_none()
    {
        apply(
            db,
            tx,
            here,
            Edit {
                action: "add".into(),
                address: address.clone(),
            },
        )
        .await?;
        changed = true;
        Some(Registration {
            created: stamp(tx, &address).await?.ok_or(CHANGED)?,
            address,
        })
    } else {
        None
    };
    // Only after a change of its own: `p` was read without the lock, another page may have registered since.
    if changed {
        service(json!({"op":"register","provider":p.id,"revision":p.revision,"registration":registration})).await?;
    }
    Ok(())
}

pub async fn page(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let cmd: Command =
        serde_json::from_value(Value::Object(auth_sessions::object(request, false).await?))
            .map_err(|_| invalid())?;
    let (tx, here) = editing(&db, &headers).await?;
    if !db.origin().starts_with("https://") || !here.starts_with("https://") {
        return if matches!(cmd, Command::Sync {}) {
            Ok(Json(json!({"https":false})))
        } else {
            Err(ADDRESS)
        };
    }
    // The update service may take long: it is asked without the lock that invitations and accounts wait for.
    tx.commit().await?;
    if let Command::Disable { provider, .. } | Command::Forget { provider, .. } = &cmd {
        let current = service(json!({"op":"sync"})).await?;
        if here != db.origin()
            && current.providers.iter().any(|p| {
                p.id == *provider
                    && (p.address == here
                        || p.registration.as_ref().is_some_and(|r| r.address == here))
            })
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Öffne Lumen zuerst unter deiner Adresse zuhause.",
            ));
        }
        // Nothing is changed for somebody who lost the right while the service answered.
        editing(&db, &headers).await?.0.commit().await?;
    }
    let mut status = match service(json!(cmd)).await {
        Err(_) if matches!(cmd, Command::Sync {}) && !crate::server_updates::has_service() => {
            return Ok(Json(
                json!({"https":true,"available":false,"cluster":crate::server_updates::cluster_installation()}),
            ));
        }
        // It renews itself, for one: the page keeps what it shows and asks again.
        Err(ApiError(StatusCode::SERVICE_UNAVAILABLE, _)) if matches!(cmd, Command::Sync {}) => {
            return if outdated().await {
                Ok(Json(
                    json!({"https":true,"available":false,"outdated":true,"cluster":crate::server_updates::cluster_installation()}),
                ))
            } else {
                Err(SILENT)
            };
        }
        answer => answer?,
    };
    // Rights and address again: either may have been taken away while the service answered.
    let (mut tx, here) = editing(&db, &headers).await?;
    for p in &mut status.providers {
        reconcile(&db, &mut tx, here, p).await?;
    }
    tx.commit().await?;
    Ok(Json(
        json!({"https":true,"available":true,"installation":db.origin(),"cluster":status.cluster,"providers":status.providers}),
    ))
}
