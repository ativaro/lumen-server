//! Teilaufträge (Zielbild, Punkt 6): ein Lauf gibt eine abgegrenzte Arbeit an einen Teil weiter.
//!
//! Der Teil ist ein gewöhnlicher Auftrag auf dem einen Lauf-Weg: eine eigene Zeile in `tasks` mit eigenem
//! Gespräch, eigener Engine-Sitzung und derselben Grenzregel (`taskexec_engine::LIMITS`). Es gibt keine Lauf-Art
//! und kein Feld in `Run` oder `Tools`. Dass ein Auftrag ein Teil ist, steht nur an der Zeile
//! (`tasks.delegated_by`) und wird dort gelesen, wo Eigenschaften eines Auftrags ohnehin gelesen werden.
//! Was ein Teil nicht darf, ist eine Eigenschaft des Werkzeugs (`parent_only`), keine Liste je Lauf-Art.
use crate::{access::RequestTransaction, api::ApiError, tool_contract};
use axum::http::StatusCode;
use uuid::Uuid;

const PARENT_ONLY: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Lauf ist ein Teilauftrag. Merken, die Person erreichen, wecken und weitere Teilaufträge gehören dem Lauf, der ihn angelegt hat: Deine Antwort ist das Ergebnis, nur ihr Text geht zurück, und der Hauptlauf entscheidet, was davon die Person erfährt oder sich Lumen merkt.",
);

/// Whether this task may use the tool: a subtask may not use a tool that only the run with the person's request
/// has (`tool_contract::parent_only`). The one place where the property meets the task's row.
pub(crate) async fn allowed(
    tx: &mut RequestTransaction,
    task: Uuid,
    name: &str,
) -> Result<(), ApiError> {
    if !tool_contract::parent_only(name) {
        return Ok(());
    }
    let part: bool = sqlx::query_scalar("SELECT delegated_by IS NOT NULL FROM tasks WHERE id=$1")
        .bind(task)
        .fetch_optional(tx.connection())
        .await?
        .unwrap_or(false);
    if part {
        return Err(PARENT_ONLY);
    }
    Ok(())
}
