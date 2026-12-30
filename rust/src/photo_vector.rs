//! The image codec is part of the model identity. The fixed mean is the arithmetic
//! mean of 120 unit image vectors, in little-endian f32, one per dimension.
use serde_json::json;
use std::time::Duration;

pub(crate) const MODEL: &str = "siglip2-b16-224-v1-mu1";
const WIDTH: usize = 768;
const SCALE: f32 = i16::MAX as f32;
static MEAN: std::sync::LazyLock<[f32; WIDTH]> = std::sync::LazyLock::new(|| {
    let bytes = include_bytes!("photo_vector_mean.bin").as_chunks::<4>().0;
    std::array::from_fn(|i| f32::from_le_bytes(bytes[i]))
});

/// An image encoder emits unit vectors. Check also at the publication
/// boundary before quantizing untrusted codec output.
pub(crate) fn image(value: &serde_json::Value) -> Option<Vec<f32>> {
    let values = vector(value.clone()).ok()?;
    let norm = values.iter().map(|x| x * x).sum::<f32>();
    ((norm - 1.).abs() < 0.001).then_some(values)
}

pub(crate) fn pack(vector: &[f32]) -> Vec<u8> {
    assert_eq!(vector.len(), WIDTH);
    let residuals = vector.iter().zip(MEAN.iter()).map(|(x, mean)| x - mean);
    let peak = residuals.clone().map(f32::abs).fold(0., f32::max);
    if peak == 0. {
        return vec![0; WIDTH + 4];
    }
    let mut bytes = Vec::with_capacity(WIDTH + 4);
    bytes.extend(residuals.map(|x| (x / peak * 127.).round() as i8 as u8));
    bytes.extend_from_slice(&peak.to_le_bytes());
    bytes
}

pub(crate) struct Query {
    offset: f32,
    values: [i16; WIDTH],
}

pub(crate) fn query(vector: &[f32]) -> Query {
    assert_eq!(vector.len(), WIDTH);
    Query {
        offset: vector
            .iter()
            .zip(MEAN.iter())
            .map(|(x, mean)| x * mean)
            .sum(),
        values: std::array::from_fn(|i| (vector[i] * SCALE).round() as i16),
    }
}

/// A unit query bounds the integer dot product by 128 * (sqrt(768) * 32767 + 384).
pub(crate) fn score(q: &Query, packed: &[u8]) -> f32 {
    let (values, scale) = packed.split_at(WIDTH);
    let peak = f32::from_le_bytes(scale.try_into().expect("772-byte image vector"));
    let dot: i32 = q
        .values
        .iter()
        .zip(values)
        .map(|(&x, &y)| i32::from(x) * i32::from(y as i8))
        .sum();
    q.offset + peak * (dot as f32 / (127. * SCALE))
}

pub(crate) const SOCKET: (&str, &str) = ("photo-search", "query.sock");

#[derive(Debug, PartialEq, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Unavailable {
    Starting,
    ModelMissing,
    Failed,
}

pub(crate) type Reply = Result<Vec<f32>, Unavailable>;

pub(crate) fn vector(value: serde_json::Value) -> Reply {
    let vector: Vec<f32> = serde_json::from_value(value).map_err(|_| Unavailable::Failed)?;
    if vector.len() != WIDTH || !vector.iter().all(|x| x.is_finite()) {
        return Err(Unavailable::Failed);
    }
    Ok(vector)
}

async fn request(data: &std::path::Path, text: Option<&str>, wait: Duration) -> Reply {
    let message = match text {
        Some(text) => json!({"op":"embed","text":text}),
        None => json!({"op":"warm"}),
    };
    use Unavailable::{Failed, Starting};
    let mut response = tokio::time::timeout(
        wait,
        crate::memory_model::exchange(data, SOCKET, message, wait),
    )
    .await
    .map_err(|_| Starting)?
    .map_err(|_| Failed)?;
    match response["state"].as_str() {
        Some("ready") if text.is_none() => Ok(Vec::new()),
        Some("ready") => vector(response["vector"].take()),
        _ => Err(serde_json::from_value(response["state"].take()).unwrap_or(Failed)),
    }
}

pub(crate) async fn warm() {
    let _ = request(
        &crate::memory_model::data(),
        None,
        Duration::from_millis(250),
    )
    .await;
}

pub(crate) async fn embed(text: &str, wait: Duration) -> Reply {
    request(&crate::memory_model::data(), Some(text), wait).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn packed_scores_preserve_cosines() {
        let row = |seed: usize| {
            let mut v: Vec<_> = (0..WIDTH)
                .map(|i| ((i + 3) * (seed + 29) % 109) as f32 - 54.0)
                .collect();
            v[4] = 400.0;
            let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
            v.iter_mut().for_each(|x| *x /= norm);
            v
        };
        for i in 0..10 {
            let image = row(i);
            let packed = pack(&image);
            assert_eq!(packed.len(), WIDTH + 4);
            for j in 0..10 {
                let text = row(j);
                let exact: f32 = image.iter().zip(&text).map(|(x, y)| x * y).sum();
                let actual = score(&query(&text), &packed);
                assert!(
                    (actual - exact).abs() <= 0.005,
                    "{i} {j}: {actual} vs {exact}"
                );
            }
        }
    }
}
