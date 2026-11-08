//! A bounded attachment stream uses the same live source checks as Drive copies.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    mail_folders::Read,
};
use axum::{
    body::Body,
    extract::{Path, Query, State},
    http::{HeaderMap, Uri},
    response::Response,
};
use serde::Deserialize;
use uuid::Uuid;

#[derive(Deserialize)]
pub(crate) struct QueryPage {
    validity: u32,
    #[serde(default = "inbox")]
    folder: String,
}
fn inbox() -> String {
    "INBOX".into()
}
pub(crate) async fn download(
    State(db): State<Database>,
    Path((id, uid, part)): Path<(Uuid, u32, usize)>,
    headers: HeaderMap,
    uri: Uri,
    Query(query): Query<QueryPage>,
) -> Result<Response, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    if uid == 0 || query.validity == 0 || part >= 1000 {
        return Err(invalid());
    }
    crate::mail_transport::mailbox_name(&query.folder)?;
    let (head_send, head) = tokio::sync::oneshot::channel();
    let (send, receive) = tokio::sync::mpsc::channel(2);
    let job = tokio::spawn(async move {
        let work = async {
            let page = crate::mail_transport::AttachmentPage {
                message: crate::mail_transport::MessagePage {
                    folder: query.folder,
                    uid,
                    validity: query.validity,
                },
                part,
                output: crate::mail_transport::AttachmentOutput::Stream {
                    head: head_send,
                    chunks: send.clone(),
                },
                limit: u64::from(u32::MAX),
            };
            let (tx, _, _) =
                crate::mail_folders::request(&db, &headers, id, Read::Attachment(page)).await?;
            tx.commit().await?;
            Ok::<_, ApiError>(())
        };
        let result = tokio::select! {_=send.closed()=>return Ok(()),result=work=>result};
        if result.is_err() {
            let _ = send
                .send(Err(std::io::Error::other("Anhangübertragung beendet.")))
                .await;
        }
        result
    });
    let metadata = match head.await {
        Ok(value) => value,
        Err(_) => {
            return match job.await {
                Ok(Err(error)) => Err(error),
                _ => Err(invalid()),
            };
        }
    };
    let name = metadata["name"]
        .as_str()
        .ok_or_else(invalid)?
        .replace('\\', "/");
    let name = name
        .rsplit('/')
        .next()
        .filter(|v| !v.is_empty())
        .unwrap_or("attachment");
    Response::builder()
        .header("content-type", "application/octet-stream")
        .header(
            "content-disposition",
            format!(
                "attachment; filename*=UTF-8''{}",
                percent_encoding::utf8_percent_encode(name, percent_encoding::NON_ALPHANUMERIC)
            ),
        )
        .header("content-security-policy", "default-src 'none'; sandbox")
        .header("x-content-type-options", "nosniff")
        .header("cache-control", "no-store")
        .body(Body::from_stream(
            tokio_stream::wrappers::ReceiverStream::new(receive),
        ))
        .map_err(|_| invalid())
}
