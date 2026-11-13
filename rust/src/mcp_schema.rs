//! Validate the selected tool's declared arguments without filesystem or network schema resolution.
use crate::api::ApiError;
use axum::http::StatusCode;
use serde_json::Value;

struct LocalOnly;
impl jsonschema::Retrieve for LocalOnly {
    fn retrieve(
        &self,
        _: &jsonschema::Uri<String>,
    ) -> Result<Value, Box<dyn std::error::Error + Send + Sync>> {
        Err("External schema references are not available".into())
    }
}
pub(crate) fn validate(schema: &Value, arguments: &Value) -> Result<(), ApiError> {
    let invalid = || {
        ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Die Parameter passen nicht zum gewählten MCP-Werkzeug.",
        )
    };
    if !schema.is_object()
        || !arguments.is_object()
        || schema.to_string().len() > 65536
        || arguments.to_string().len() > 16000
    {
        return Err(invalid());
    }
    if valid(schema, arguments) {
        Ok(())
    } else {
        Err(invalid())
    }
}

/// Whether the arguments satisfy the declared schema; no size bound of its own.
pub(crate) fn valid(schema: &Value, arguments: &Value) -> bool {
    jsonschema::options()
        .with_draft(jsonschema::Draft::Draft202012)
        .should_validate_formats(false)
        .with_retriever(LocalOnly)
        .with_pattern_options(
            jsonschema::PatternOptions::fancy_regex()
                .backtrack_limit(10000)
                .size_limit(1024 * 1024)
                .dfa_size_limit(1024 * 1024),
        )
        .build(schema)
        .is_ok_and(|validator| validator.is_valid(arguments))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn declared_arguments_and_local_references_are_enforced() {
        let schema = json!({"type":"object","properties":{"limit":{"$ref":"#/$defs/count"}},"required":["limit"],"additionalProperties":false,"$defs":{"count":{"type":"integer","minimum":1,"maximum":100}}});
        assert!(validate(&schema, &json!({"limit":2})).is_ok());
        for args in [
            json!({}),
            json!({"limit":"2"}),
            json!({"limit":101}),
            json!({"limit":2,"extra":true}),
        ] {
            assert!(validate(&schema, &args).is_err());
        }
        for reference in [
            "file:///etc/passwd",
            "http://127.0.0.1/schema",
            "https://example.com/schema",
        ] {
            assert!(validate(&json!({"$ref":reference}), &json!({})).is_err());
        }
    }
}
