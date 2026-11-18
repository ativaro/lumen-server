//! Complete MCP JSON/SSE frames are checked before any bytes leave the relay. The checks live in the
//! engine crate shared with the desktop (`lumen_engine::frames`); here they answer with `ApiError`.
use crate::api::ApiError;
use serde_json::Value;

pub(crate) use lumen_engine::frames::{LIMIT, reflected, text};

#[derive(Default)]
pub(crate) struct Events(lumen_engine::frames::Events);
impl Events {
    pub(crate) fn push(
        &mut self,
        bytes: &[u8],
        ended: bool,
    ) -> Result<Vec<Vec<Vec<u8>>>, ApiError> {
        Ok(self.0.push(bytes, ended)?)
    }
}

pub(crate) fn json(raw: &[u8]) -> Result<Value, ApiError> {
    Ok(lumen_engine::frames::json(raw)?)
}

pub(crate) fn inspect(raw: &[u8], known: &[String]) -> Result<Value, ApiError> {
    Ok(lumen_engine::frames::inspect(raw, known)?)
}

pub(crate) fn event<F>(
    lines: Vec<Vec<u8>>,
    known: &[String],
    alias: F,
) -> Result<(Vec<u8>, Option<Value>), ApiError>
where
    F: FnMut(&str) -> Result<String, ApiError>,
{
    lumen_engine::frames::event(lines, known, alias)
}
