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
    const INVALID: &str = "Die Parameter passen nicht zum gewählten MCP-Werkzeug.";
    if !schema.is_object()
        || !arguments.is_object()
        || schema.to_string().len() > 65536
        || arguments.to_string().len() > 16000
    {
        return Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY, INVALID));
    }
    check(schema, arguments).map_err(|why| {
        crate::api::carried(
            StatusCode::UNPROCESSABLE_ENTITY,
            &format!("Die Parameter passen nicht zum gewählten MCP-Werkzeug: {why}."),
            INVALID,
        )
    })
}

/// Whether the arguments satisfy the declared schema; no size bound of its own. Otherwise up to
/// three places where they do not, each as field path and reason. Only the path and the schema's
/// own words are named, never a value from the arguments (they may carry secrets or foreign text).
pub(crate) fn check(schema: &Value, arguments: &Value) -> Result<(), String> {
    let Ok(validator) = jsonschema::options()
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
    else {
        return Err("das Werkzeug hat kein gültiges Schema".into());
    };
    let found: Vec<String> = validator
        .iter_errors(arguments)
        .take(3)
        .map(|error| reason(schema, &error))
        .collect();
    if found.is_empty() {
        Ok(())
    } else {
        Err(found.join("; "))
    }
}

/// A property name of the path as the schema could declare it; anything else is not named.
fn segment(name: &str) -> &str {
    if !name.is_empty()
        && name.len() <= 40
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    {
        name
    } else {
        "…"
    }
}

/// Values the schema allows, as it lists them; at most eight.
fn listed(values: &Value) -> String {
    let all: Vec<String> = values
        .as_array()
        .into_iter()
        .flatten()
        .map(|v| v.as_str().map_or_else(|| v.to_string(), str::to_owned))
        .collect();
    let mut text = all.iter().take(8).cloned().collect::<Vec<_>>().join(", ");
    if all.len() > 8 {
        text.push_str(", …");
    }
    text
}

fn reason(schema: &Value, error: &jsonschema::ValidationError) -> String {
    use jsonschema::error::ValidationErrorKind as Kind;
    let path = error
        .instance_path()
        .into_iter()
        .map(|part| match part {
            jsonschema::paths::LocationSegment::Property(name) => segment(&name).to_owned(),
            jsonschema::paths::LocationSegment::Index(index) => index.to_string(),
        })
        .collect::<Vec<_>>()
        .join("/");
    let field = |name: &str| {
        if path.is_empty() {
            name.to_owned()
        } else {
            format!("{path}/{name}")
        }
    };
    let here = if path.is_empty() {
        "die Eingabe".to_owned()
    } else {
        format!("Feld „{path}“")
    };
    // The keyword's own value in the schema (a type, a limit), when the path is plain.
    let keyword = schema.pointer(error.schema_path().as_str());
    match error.kind() {
        Kind::Required { property } => format!(
            "Feld „{}“ fehlt",
            field(segment(property.as_str().unwrap_or_default()))
        ),
        Kind::AdditionalProperties { .. } | Kind::UnevaluatedProperties { .. } => {
            let parent = error
                .schema_path()
                .as_str()
                .rsplit_once('/')
                .and_then(|(parent, _)| schema.pointer(parent));
            let known: Vec<&str> = parent
                .and_then(|p| p["properties"].as_object())
                .map(|p| p.keys().map(String::as_str).collect())
                .unwrap_or_default();
            if known.is_empty() {
                format!("{here} enthält ein unbekanntes Feld")
            } else {
                format!(
                    "{here} enthält ein unbekanntes Feld (erlaubt: {})",
                    known.join(", ")
                )
            }
        }
        Kind::Type { .. } => match keyword {
            Some(Value::String(kind)) => format!("{here} hat den falschen Typ (erwartet: {kind})"),
            Some(kinds @ Value::Array(_)) => {
                format!("{here} hat den falschen Typ (erwartet: {})", listed(kinds))
            }
            _ => format!("{here} hat den falschen Typ"),
        },
        Kind::Enum { options } => {
            format!("{here}: Wert nicht erlaubt (erlaubt: {})", listed(options))
        }
        Kind::Constant { .. } => format!("{here}: Wert nicht erlaubt"),
        Kind::MinLength { limit } => format!("{here} ist zu kurz (mindestens {limit} Zeichen)"),
        Kind::MaxLength { limit } => format!("{here} ist zu lang (höchstens {limit} Zeichen)"),
        Kind::MinItems { limit } => format!("{here} hat zu wenige Einträge (mindestens {limit})"),
        Kind::MaxItems { limit } => format!("{here} hat zu viele Einträge (höchstens {limit})"),
        Kind::Minimum { limit } | Kind::ExclusiveMinimum { limit } => {
            format!("{here}: Wert außerhalb des erlaubten Bereichs (Grenze unten: {limit})")
        }
        Kind::Maximum { limit } | Kind::ExclusiveMaximum { limit } => {
            format!("{here}: Wert außerhalb des erlaubten Bereichs (Grenze oben: {limit})")
        }
        Kind::Pattern { .. } | Kind::Format { .. } => {
            format!("{here} hat nicht die erlaubte Form")
        }
        Kind::AnyOf { .. } | Kind::OneOfNotValid { .. } | Kind::OneOfMultipleValid { .. } => {
            format!("{here} passt zu keiner der erlaubten Formen")
        }
        _ => format!("{here}: Wert nicht erlaubt"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn a_refusal_names_field_and_reason_never_a_value() {
        let schema = json!({"type":"object","additionalProperties":false,"required":["items"],"properties":{"items":{"type":"array","maxItems":2,"items":{"type":"object","additionalProperties":false,"required":["kind"],"properties":{"kind":{"type":"string","enum":["state","fact"]},"text":{"type":"string","maxLength":5},"percent":{"type":"integer","minimum":0}}}}}});
        let secret = "geheim-wert-123";
        for (args, said) in [
            (json!({}), "Feld „items“ fehlt"),
            (json!({"items":[{}]}), "Feld „items/0/kind“ fehlt"),
            (
                json!({"items":[{"kind":"state","geheim":secret}]}),
                "Feld „items/0“ enthält ein unbekanntes Feld (erlaubt: kind, percent, text)",
            ),
            (
                json!({"items":[{"kind":7}]}),
                "Feld „items/0/kind“ hat den falschen Typ (erwartet: string)",
            ),
            (
                json!({"items":[{"kind":secret}]}),
                "Feld „items/0/kind“: Wert nicht erlaubt (erlaubt: state, fact)",
            ),
            (
                json!({"items":[{"kind":"fact","text":secret}]}),
                "Feld „items/0/text“ ist zu lang (höchstens 5 Zeichen)",
            ),
            (
                json!({"items":[{"kind":"fact","percent":-4}]}),
                "Feld „items/0/percent“: Wert außerhalb des erlaubten Bereichs (Grenze unten: 0)",
            ),
            (
                json!({"items":[{"kind":"fact"},{"kind":"fact"},{"kind":"fact"}]}),
                "Feld „items“ hat zu viele Einträge (höchstens 2)",
            ),
            (
                json!({secret:1,"items":[{"kind":"fact"}]}),
                "die Eingabe enthält ein unbekanntes Feld (erlaubt: items)",
            ),
        ] {
            let why = check(&schema, &args).unwrap_err();
            assert!(why.contains(said), "{why}");
            assert!(!why.contains(secret), "{why}");
            assert!(!why.contains("-4"), "{why}");
        }
        assert!(check(&schema, &json!({"items":[{"kind":"fact","text":"kurz"}]})).is_ok());
    }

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
