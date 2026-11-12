//! Automatic Photos scheduling for the native worker clock; no HTTP or model-callable endpoint.
use crate::{access::Database, api::ApiError, photo_catalog::ELIGIBLE};

pub(crate) const HISTORY: &str = "LEFT JOIN LATERAL (SELECT t.*, (SELECT count(*) FROM tasks retry WHERE retry.media_file=f.id AND retry.kind='photo_analyze' AND retry.photo_background AND retry.state IN ('failed','interrupted') AND retry.created>coalesce((SELECT max(manual.created) FROM tasks manual WHERE manual.media_file=f.id AND manual.kind='photo_analyze' AND NOT manual.photo_background),'-infinity')) AS attempts FROM tasks t WHERE t.media_file=f.id AND t.kind='photo_analyze' ORDER BY t.created DESC,t.id DESC LIMIT 1) analysis_task ON true";
pub(crate) const ANALYSIS_STATE: &str = "CASE WHEN NOT library.auto_analysis THEN 'disabled' WHEN analysis_task.state IN ('paused','pause_requested') THEN 'paused' WHEN analysis_task.state='cancelled' THEN 'cancelled' WHEN analysis_task.state IN ('queued','running') THEN analysis_task.state WHEN analysis_task.state IN ('failed','interrupted') AND analysis_task.attempts>=3 THEN 'failed' WHEN analysis_task.state IN ('failed','interrupted') AND analysis_task.updated+interval '1 minute'*power(2,greatest(0,analysis_task.attempts-1))>now() THEN 'retry_waiting' ELSE 'pending' END";

pub(crate) fn candidates_sql() -> String {
    format!(
        "SELECT chosen.* FROM (SELECT DISTINCT ON (actor.id) f.id,actor.id AS actor_id,f.created,CASE WHEN p.file_id IS NULL THEN 'photo_process' ELSE 'photo_analyze' END AS kind,CASE WHEN p.file_id IS NULL THEN 0 ELSE 1 END AS priority,(SELECT max(prior.created) FROM tasks prior WHERE prior.actor_id=actor.id AND prior.photo_background) AS last_scheduled FROM files f JOIN photo_libraries library ON library.data_owner=f.data_owner AND library.enabled LEFT JOIN photos p ON p.file_id=f.id LEFT JOIN photo_analysis a ON a.file_id=f.id {HISTORY} JOIN LATERAL (SELECT u.id FROM users u WHERE u.active AND lumen_data_actor_role(f.data_owner,u.id)='manager' ORDER BY (u.id=(f.data_owner).user_id) DESC,u.id LIMIT 1) actor ON true WHERE {ELIGIBLE} AND f.mime LIKE 'image/%' AND ((p.file_id IS NULL AND NOT EXISTS(SELECT 1 FROM tasks t WHERE (t.media_file=f.id AND t.kind IN ('photo_process','photo_analyze','photo_ocr')) OR (t.kind='photo_import' AND EXISTS(SELECT 1 FROM photo_import_items i WHERE i.file_id=f.id AND i.import_id=t.photo_import_id)))) OR (p.file_id IS NOT NULL AND a.file_id IS NULL AND $2 AND ({ANALYSIS_STATE})='pending' AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.media_file=f.id AND t.kind IN ('photo_process','photo_ocr') AND t.state IN ('queued','running','paused','pause_requested')))) AND NOT EXISTS(SELECT 1 FROM tasks busy WHERE busy.actor_id=actor.id AND busy.photo_background AND busy.state NOT IN ('completed','failed','cancelled','interrupted')) ORDER BY actor.id,priority,f.created,f.id) chosen ORDER BY priority,last_scheduled NULLS FIRST,created,id LIMIT $3"
    )
}

pub(crate) async fn produce(db: &Database, analysis: bool) -> Result<bool, ApiError> {
    let Some(permit) = db.photo_schedule(analysis).await? else {
        return Ok(false);
    };
    let mut created = false;
    for &(file, actor, analysis) in &permit.candidates {
        match crate::photo_submit::background(db, file, actor, analysis).await {
            Ok(value) => created |= value,
            Err(ApiError(code, _)) if matches!(code.as_u16(), 403 | 404 | 409 | 422) => {}
            Err(error) => return Err(error),
        }
    }
    Ok(created)
}
