//! The compact text tower shares pooling and unit normalization with image analysis.
use crate::{
    model,
    siglip::{self, WIDTH},
    table::Table,
};
use ort::{session::Session, value::TensorRef};
use serde_json::{Value, json};
use std::{
    io::{self, Write},
    path::Path,
};
use tokenizers::{Tokenizer, TruncationParams};

pub const MODEL: (&str, &str) = (
    "text_model_n8b32.onnx",
    "1ce5f364e33a40bd96df215217fe3c9eecbffd09c21b1a797794657264c2b358",
);
const LENGTH: usize = 64;

fn tokenizer(bytes: &[u8]) -> Result<Tokenizer, String> {
    let mut tokenizer = Tokenizer::from_bytes(bytes).map_err(|e| e.to_string())?;
    tokenizer
        .with_truncation(Some(TruncationParams {
            max_length: LENGTH,
            ..Default::default()
        }))
        .map_err(|e| e.to_string())?;
    Ok(tokenizer)
}

fn tokens(tokenizer: &Tokenizer, text: &str) -> Result<Vec<u32>, String> {
    let encoded = tokenizer
        .encode(text.to_lowercase(), true)
        .map_err(|e| e.to_string())?;
    Ok(encoded.get_ids().to_vec())
}

struct Encoder {
    tokenizer: Tokenizer,
    session: Session,
    table: Table,
}

impl Encoder {
    fn load(models: &Path) -> Result<Self, String> {
        let tokenizer = tokenizer(&model::verified(models, siglip::TOKENIZER)?)?;
        let session = model::session(&model::verified(models, MODEL)?)?;
        let table = Table::open(models)?;
        Ok(Self {
            tokenizer,
            session,
            table,
        })
    }

    fn vector(&mut self, text: &str) -> Result<Vec<f32>, String> {
        let ids = tokens(&self.tokenizer, text)?;
        let data = self.table.embeddings(&ids)?;
        let tensor = TensorRef::from_array_view(([1, LENGTH, WIDTH], data.as_slice()))
            .map_err(|e| e.to_string())?;
        siglip::pooled(&mut self.session, "token_embeds", tensor.into())
    }
}

pub fn stream(models: &Path) -> Result<(), String> {
    let mut encoder = Encoder::load(models)?;
    let mut output = io::stdout().lock();
    writeln!(output, "ready").map_err(|e| e.to_string())?;
    for line in io::stdin().lines() {
        let line = line.map_err(|e| e.to_string())?;
        let (receipt, raw) = line.split_once(' ').ok_or("Missing search text")?;
        let text: String = serde_json::from_str(raw).map_err(|e| e.to_string())?;
        let result = json!({"vector": encoder.vector(&text)?});
        writeln!(output, "{receipt} {result}").map_err(|e| e.to_string())?;
    }
    Ok(())
}

/// Normalized output of the pinned full-precision encoder for the lowercase sentence.
pub fn check(models: &Path) -> Result<Value, String> {
    let reference = include_bytes!("text_reference.bin").as_chunks::<4>().0;
    let reference: [f32; WIDTH] = std::array::from_fn(|i| f32::from_le_bytes(reference[i]));
    let vector = Encoder::load(models)?.vector(include_str!("text_reference.txt").trim())?;
    let cosine = siglip::cosine(&vector, &reference);
    if cosine < 0.995 {
        return Err(format!(
            "Search text differs from reference: cosine {cosine}"
        ));
    }
    Ok(json!({"cosine":cosine}))
}
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn words() -> Tokenizer {
        let source = json!({
            "pre_tokenizer": {"type":"WhitespaceSplit"},
            "model":{"type":"WordLevel","vocab":{"?":0,"<end>":1,"öl":2},"unk_token":"?"},
            "post_processor":{"type":"TemplateProcessing",
                "single":[{"Sequence":{"id":"A","type_id":0}},{"SpecialToken":{"id":"<end>","type_id":0}}],
                "pair":[{"Sequence":{"id":"A","type_id":0}},{"Sequence":{"id":"B","type_id":1}}],
                "special_tokens":{"<end>":{"id":"<end>","ids":[1],"tokens":["<end>"]}}}
        });
        tokenizer(source.to_string().as_bytes()).unwrap()
    }

    #[test]
    fn lowercases_unicode_before_encoding() {
        assert_eq!(tokens(&words(), "ÖL").unwrap(), [2, 1]);
    }

    #[test]
    fn keeps_the_end_token_inside_the_window() {
        let ids = tokens(&words(), &"öl ".repeat(80)).unwrap();
        assert_eq!(ids.len(), 64);
        assert_eq!(ids[63], 1);
    }
}
