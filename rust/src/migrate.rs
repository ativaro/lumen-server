//! Schema migrations and first-start files, run by the native owner before it serves.
use std::{
    error::Error,
    fs,
    io::Write,
    os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    path::PathBuf,
};

use ring::hmac;
use sqlx::Connection;

const MIGRATIONS: &[(&str, &str)] = include!(concat!(env!("OUT_DIR"), "/migrations.rs"));
/// Installations older than this were converted by the last Python release, never here.
const OWNERSHIP_CUT: &str = "159_remove_workspace_entities.sql";

/// Applies every missing migration in one transaction; replicas serialise on the advisory lock.
/// A new installation then gets its service key.
pub async fn run(url: &str) -> Result<usize, Box<dyn Error>> {
    let mut connection = sqlx::PgConnection::connect(url).await?;
    let mut tx = connection.begin().await?;
    sqlx::query("SELECT pg_advisory_xact_lock(86249001)")
        .execute(&mut *tx)
        .await?;
    sqlx::raw_sql("CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY)")
        .execute(&mut *tx)
        .await?;
    let applied: Vec<String> = sqlx::query_scalar("SELECT version FROM schema_migrations")
        .fetch_all(&mut *tx)
        .await?;
    if !applied.is_empty() && !applied.iter().any(|name| name == OWNERSHIP_CUT) {
        return Err("This installation predates the ownership cut-over; update it with the last Python release first.".into());
    }
    let mut count = 0;
    for (name, text) in MIGRATIONS {
        if applied.iter().any(|done| done == name) {
            continue;
        }
        sqlx::raw_sql(*text)
            .execute(&mut *tx)
            .await
            .map_err(|error| format!("migration {name} failed: {error}"))?;
        sqlx::query("INSERT INTO schema_migrations VALUES ($1)")
            .bind(name)
            .execute(&mut *tx)
            .await?;
        count += 1;
    }
    tx.commit().await?;
    crate::service_config::prepare_at_start(&mut connection).await?;
    connection.close().await?;
    Ok(count)
}

/// The Code runtime's own capability, derived from the secret key and never the key itself.
pub fn runtime_files() -> Result<(), Box<dyn Error>> {
    let root =
        PathBuf::from(std::env::var("LUMEN_DATA").unwrap_or_else(|_| ".runtime/data".into()));
    fs::create_dir_all(&root)?;
    let private = |path: &PathBuf| {
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(path)
    };
    private(&root.join("code-projects"))?;
    if std::env::var_os("LUMEN_CODE_RUNTIME_TOKEN").is_some() {
        return Ok(());
    }
    let path = std::env::var("LUMEN_CODE_RUNTIME_TOKEN_FILE")
        .map(PathBuf::from)
        .unwrap_or_else(|_| root.join("code-runtime/token"));
    if let Some(parent) = path.parent() {
        private(&parent.to_path_buf())?;
    }
    let secret = std::env::var("LUMEN_SECRET_KEY").map_err(|_| "LUMEN_SECRET_KEY is required")?;
    let key = hmac::Key::new(hmac::HMAC_SHA256, secret.as_bytes());
    let value: String = hmac::sign(&key, b"lumen-code-runtime/v1")
        .as_ref()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    let temporary = path.with_extension("new");
    let mut output = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .custom_flags(rustix::fs::OFlags::NOFOLLOW.bits() as i32)
        .open(&temporary)?;
    output.write_all(value.as_bytes())?;
    fs::rename(temporary, path)?;
    Ok(())
}
