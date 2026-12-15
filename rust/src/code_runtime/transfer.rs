//! Binary framing for the authenticated project handoff, never for public uploads.
use axum::body::{Body, Bytes};
use futures_util::{StreamExt, stream};
use lumen_engine::TRANSFER_LIMIT;

pub(crate) const MIME: &str = "application/vnd.lumen.code-session";
pub(crate) const CONTROL: usize = 16 * 1024 * 1024;

fn header(a: usize, b: usize) -> [u8; 16] {
    let mut h = [0; 16];
    h[..8].copy_from_slice(&(a as u64).to_be_bytes());
    h[8..].copy_from_slice(&(b as u64).to_be_bytes());
    h
}
fn valid(a: usize, b: usize) -> bool {
    (1..=CONTROL).contains(&a) && (1..=TRANSFER_LIMIT).contains(&b)
}
fn frame(ctrl: Vec<u8>, data: Vec<u8>) -> Result<[Bytes; 3], ()> {
    if !valid(ctrl.len(), data.len()) {
        return Err(());
    }
    Ok([
        Bytes::copy_from_slice(&header(ctrl.len(), data.len())),
        ctrl.into(),
        data.into(),
    ])
}
pub(crate) fn send(
    ctrl: Vec<u8>,
    data: Vec<u8>,
) -> Result<impl futures_util::Stream<Item = Result<Bytes, std::io::Error>>, ()> {
    Ok(stream::iter(frame(ctrl, data)?.into_iter().map(Ok)))
}
pub(crate) async fn receive(body: Body) -> Result<(Vec<u8>, Vec<u8>), ()> {
    let mut src = body.into_data_stream();
    let mut buf = Bytes::new();
    let mut take = async |count: usize| -> Result<Vec<u8>, ()> {
        let mut out = Vec::new();
        out.try_reserve_exact(count).map_err(|_| ())?;
        while out.len() < count {
            if buf.is_empty() {
                buf = src.next().await.ok_or(())?.map_err(|_| ())?;
            }
            let size = buf.len().min(count - out.len());
            out.extend_from_slice(&buf.split_to(size));
        }
        Ok(out)
    };
    let h = take(16).await?;
    let len = |s: &[u8]| {
        usize::try_from(u64::from_be_bytes(s.try_into().map_err(|_| ())?)).map_err(|_| ())
    };
    let (a, b) = (len(&h[..8])?, len(&h[8..])?);
    if !valid(a, b) {
        return Err(());
    }
    let value = (take(a).await?, take(b).await?);
    if !buf.is_empty() {
        return Err(());
    }
    while let Some(rest) = src.next().await {
        if !rest.map_err(|_| ())?.is_empty() {
            return Err(());
        }
    }
    Ok(value)
}
#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn framing_requires_both_lengths_and_exact_end() {
        let parts = frame(b"{}".to_vec(), vec![1; 16 * 1024 * 1024 + 1]).unwrap();
        let body = Body::from_stream(futures_util::stream::iter(
            parts.into_iter().map(Ok::<_, std::io::Error>),
        ));
        let (control, snapshot) = receive(body).await.unwrap();
        assert_eq!(control, b"{}");
        assert_eq!(snapshot.len(), 16 * 1024 * 1024 + 1);
        for (ctrl, data) in [
            (0, 2),
            (2, 0),
            (CONTROL + 1, 1),
            (1, TRANSFER_LIMIT + 1),
            (usize::MAX, 1),
            (2, 1),
            (2, 3),
        ] {
            let mut bytes = Vec::from(header(ctrl, data));
            bytes.extend_from_slice(b"{}ab");
            assert!(receive(Body::from(bytes)).await.is_err());
        }
        for size in 0..16 {
            assert!(receive(Body::from(vec![0; size])).await.is_err())
        }
    }
}
