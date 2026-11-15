use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
    file_storage::{DAMAGED, Location, Object},
    photo_media::{self, Variant},
};
use axum::{
    body::{Body, Bytes},
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::Response,
};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    time::Duration,
};
use tokio::{
    sync::{Semaphore, mpsc},
    task::JoinSet,
};
use uuid::Uuid;

const CHUNK: usize = 127 * 1024;
static BATCHES: Semaphore = Semaphore::const_new(4);
static READS: Semaphore = Semaphore::const_new(8);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Fotofreigabe wurde während des Lesens geändert.",
);

async fn bytes(
    location: Location,
    size: u64,
    digest: String,
    mime: &str,
) -> Result<Vec<u8>, ApiError> {
    if size > 2 * 1024 * 1024
        || !matches!(
            mime,
            "image/jpeg" | "image/png" | "image/webp" | "image/gif"
        )
    {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Diese Vorschau benötigt einen einzelnen Abruf.",
        ));
    }
    let _slot = READS.acquire().await.map_err(|_| DAMAGED)?;
    let mut object = Object::open(location, false).await?;
    if object.size != size {
        return Err(CHANGED);
    }
    let mut data = Vec::with_capacity(size as usize);
    while data.len() < size as usize {
        let slice = object
            .read(data.len() as u64, size as usize - data.len())
            .await?;
        if slice.is_empty() {
            return Err(CHANGED);
        }
        data.extend_from_slice(&slice);
    }
    if Sha256::digest(&data)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>()
        != digest
    {
        return Err(CHANGED);
    }
    Ok(data)
}

struct Frame {
    ids: Vec<Uuid>,
    data: Vec<u8>,
}
struct Stream {
    db: Database,
    headers: HeaderMap,
    initial: HashMap<Uuid, Variant>,
    send: mpsc::Sender<Bytes>,
}
impl Stream {
    async fn flush(&self, frame: &mut Frame) -> Result<(), ApiError> {
        if frame.ids.is_empty() {
            return Ok(());
        }
        // Wait for consumer capacity before checking authority. No stale frame waits on a full channel.
        let permit = self.send.reserve().await.map_err(|_| DAMAGED)?;
        let mut tx = self
            .db
            .begin(&self.headers, &Method::GET, Scope::Area("photos"))
            .await?;
        let current =
            photo_media::snapshot(&mut tx, &frame.ids, "thumbnail", self.db.origin()).await?;
        if current
            .iter()
            .any(|(id, v)| v.stamp != self.initial[id].stamp)
        {
            return Err(CHANGED);
        }
        tx.commit().await?;
        permit.send(Bytes::from(std::mem::take(&mut frame.data)));
        frame.ids.clear();
        Ok(())
    }
}

pub(crate) async fn batch(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    let Query(params) =
        Query::<Vec<(String, String)>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let ids = params
        .iter()
        .filter(|(k, _)| k == "ids")
        .map(|(_, v)| Uuid::parse_str(v))
        .collect::<Result<Vec<_>, _>>()
        .map_err(|_| invalid())?;
    if ids.is_empty() || ids.len() > 32 {
        return Err(invalid());
    }
    if ids.iter().collect::<HashSet<_>>().len() != ids.len() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Bitte jedes Foto nur einmal auswählen.",
        ));
    }
    let mut validators = HashMap::new();
    for (_, value) in params.iter().filter(|(key, _)| key == "etag") {
        let (id, digest) = value.split_once(':').ok_or_else(invalid)?;
        let id = Uuid::parse_str(id).map_err(|_| invalid())?;
        if !ids.contains(&id)
            || digest.len() != 64
            || !digest
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            || validators.insert(id, digest.to_owned()).is_some()
        {
            return Err(invalid());
        }
    }
    let slot = BATCHES.try_acquire().map_err(|_| {
        ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Fotovorschauen werden geladen. Bitte kurz warten.",
        )
    })?;
    let initial = photo_media::snapshot(&mut tx, &ids, "thumbnail", db.origin()).await?;
    let mut locations = tx
        .photo_locations(&initial.values().map(|v| v.id).collect::<Vec<_>>())
        .await?;
    tx.commit().await?;
    let mut work = Vec::new();
    for id in ids {
        let v = &initial[&id];
        work.push((
            id,
            locations.remove(&v.id).ok_or(DAMAGED)?,
            v.row["size"].as_u64().ok_or(DAMAGED)?,
            v.row["sha256"].as_str().ok_or(DAMAGED)?.to_owned(),
            v.row["mime"].as_str().ok_or(DAMAGED)?.to_owned(),
            validators.get(&id) == v.row["sha256"].as_str().map(|v| v.to_owned()).as_ref(),
        ));
    }
    let boundary = format!("lumen-{}", Uuid::new_v4().simple());
    let content_type = format!("multipart/form-data; boundary={boundary}");
    let (send, receive) = mpsc::channel::<Bytes>(1);
    let stream = Stream {
        db,
        headers,
        initial,
        send,
    };
    tokio::spawn(async move {
        let _slot = slot;
        let run = async {
            let mut frame = Frame {
                ids: vec![],
                data: vec![],
            };
            let mut errors = json!({});
            let mut pool = JoinSet::new();
            let mut pending = work.into_iter();
            let mut started = false;
            let delivery=async{
                loop{
                    while pool.len()<8 {
                        let Some((id,loc,size,sha,mime,unchanged))=pending.next() else{break};
                        pool.spawn(async move{let data=if unchanged{Ok(Vec::new())}else{bytes(loc,size,sha.clone(),&mime).await};(id,data,mime,sha,unchanged)});
                    }
                    let Some(read)=pool.join_next().await else{break};
                    let (id,result,mime,sha,unchanged)=read.map_err(|_|DAMAGED)?;
                    let data=match result{Ok(data)=>data,Err(e)=>{errors[id.to_string()]=json!(e.0.as_u16());continue}};
                    let validator=if unchanged{"X-Lumen-Not-Modified: 1\r\n"}else{""};
                    let header=format!("--{boundary}\r\nContent-Disposition: form-data; name=\"{id}\"; filename=\"thumbnail\"\r\nContent-Type: {mime}\r\nETag: \"{sha}\"\r\n{validator}\r\n");
                    if header.len()+data.len()+2+frame.data.len()>CHUNK{stream.flush(&mut frame).await?;}
                    frame.ids.push(id);frame.data.extend(header.bytes());
                    let mut rest=data.as_slice();
                    while frame.data.len()+rest.len()+2>128*1024{
                        let take=rest.len().min(CHUNK-frame.data.len());frame.data.extend_from_slice(&rest[..take]);rest=&rest[take..];
                        stream.flush(&mut frame).await?;started=true;frame.ids.push(id);
                    }
                    frame.data.extend_from_slice(rest);frame.data.extend_from_slice(b"\r\n");
                    if started{stream.flush(&mut frame).await?;started=false;}
                }
                stream.flush(&mut frame).await
            }.await;
            if let Err(e) = delivery {
                errors["*"] = json!(e.0.as_u16());
            }
            let mut tail = String::new();
            if started {
                tail.push_str("\r\n");
            }
            if errors.as_object().is_some_and(|x| !x.is_empty()) {
                tail.push_str(&format!("--{boundary}\r\nContent-Disposition: form-data; name=\"__errors\"\r\nContent-Type: application/json\r\n\r\n{errors}\r\n"));
            }
            tail.push_str(&format!("--{boundary}--\r\n"));
            let _ = stream.send.send(Bytes::from(tail)).await;
        };
        tokio::select! {_=stream.send.closed()=>{},_=tokio::time::timeout(Duration::from_secs(45),run)=>{}}
    });
    Response::builder()
        .header("content-type", content_type)
        .header("cache-control", "private, no-store")
        .header("vary", "Cookie")
        .body(Body::from_stream(tokio_stream::StreamExt::map(
            tokio_stream::wrappers::ReceiverStream::new(receive),
            Ok::<_, std::convert::Infallible>,
        )))
        .map_err(|_| DAMAGED)
}
