//! Typed Code conditions preserve missing-value, Unicode and numeric comparisons.
use crate::api::{ApiError, invalid};
use caseless::Caseless;
use serde_json::Value;
use std::{cmp::Ordering, collections::HashSet};

fn kind(field: &str) -> Option<&'static str> {
    match field {
        "item" | "text" | "filename" | "extension" | "sender" | "recipient"
        | "attachment_names" | "subject" | "project_id" | "project_status" | "result" => {
            Some("text")
        }
        "item_index" | "size" | "weekday" | "hour" => Some("number"),
        "has_attachment" | "matched" | "success" => Some("boolean"),
        _ => None,
    }
}
pub(crate) fn validate(value: &Value, available: Option<&HashSet<String>>) -> Result<(), ApiError> {
    fn walk(v: &Value, available: Option<&HashSet<String>>, depth: usize) -> Result<(), ApiError> {
        let object = v.as_object().filter(|_| depth <= 4).ok_or_else(invalid)?;
        if object.len() == 1 {
            if let Some(rows) = v.get("all").or_else(|| v.get("any")) {
                let rows = rows
                    .as_array()
                    .filter(|r| (1..=8).contains(&r.len()))
                    .ok_or_else(invalid)?;
                for row in rows {
                    walk(row, available, depth + 1)?;
                }
                return Ok(());
            }
            if let Some(row) = v.get("not") {
                return walk(row, available, depth + 1);
            }
        }
        if object.len() != 3 {
            return Err(invalid());
        }
        let field = v["field"].as_str().ok_or_else(invalid)?;
        if available.is_some_and(|v| !v.contains(field)) {
            return Err(invalid());
        }
        let kind = kind(field).ok_or_else(invalid)?;
        let op = v["op"].as_str().ok_or_else(invalid)?;
        let expected = v.get("value").ok_or_else(invalid)?;
        let valid = if op == "exists" {
            expected.is_boolean()
        } else {
            match kind {
                "text" => {
                    matches!(op, "contains" | "equals" | "starts_with" | "ends_with")
                        && expected
                            .as_str()
                            .is_some_and(|s| s.chars().count() <= 2000 && !s.contains('\0'))
                }
                "number" => {
                    matches!(op, "equals" | "greater" | "less" | "at_least" | "at_most")
                        && expected.as_f64().is_some_and(f64::is_finite)
                }
                "boolean" => op == "equals" && expected.is_boolean(),
                _ => false,
            }
        };
        if valid { Ok(()) } else { Err(invalid()) }
    }
    if serde_json::to_vec(value).map_err(|_| invalid())?.len() > 12000 {
        return Err(invalid());
    }
    walk(value, available, 0)
}
fn numeric(a: &Value, b: &Value) -> Option<Ordering> {
    let integer = |v: &Value| {
        v.as_i64()
            .map(i128::from)
            .or_else(|| v.as_u64().map(i128::from))
    };
    fn mixed(i: i128, f: f64) -> Option<Ordering> {
        if !f.is_finite() {
            return None;
        }
        if f >= i128::MAX as f64 {
            return Some(Ordering::Less);
        }
        if f < i128::MIN as f64 {
            return Some(Ordering::Greater);
        }
        let order = i.cmp(&(f as i128));
        Some(if order != Ordering::Equal {
            order
        } else {
            0.0_f64.partial_cmp(&f.fract())?
        })
    }
    match (integer(a), integer(b)) {
        (Some(a), Some(b)) => Some(a.cmp(&b)),
        (Some(a), None) => mixed(a, b.as_f64()?),
        (None, Some(b)) => mixed(b, a.as_f64()?).map(Ordering::reverse),
        (None, None) => a.as_f64()?.partial_cmp(&b.as_f64()?),
    }
}
pub(crate) fn evaluate(value: &Value, data: &Value) -> Result<bool, ApiError> {
    validate(value, None)?;
    fn walk(v: &Value, data: &Value) -> bool {
        if let Some(rows) = v["all"].as_array() {
            return rows.iter().all(|v| walk(v, data));
        }
        if let Some(rows) = v["any"].as_array() {
            return rows.iter().any(|v| walk(v, data));
        }
        if let Some(row) = v.get("not") {
            return !walk(row, data);
        }
        let field = v["field"].as_str().expect("validated field");
        let op = v["op"].as_str().expect("validated operator");
        let actual = &data[field];
        let expected = &v["value"];
        if op == "exists" {
            return (!actual.is_null() && actual != "")
                == expected.as_bool().expect("validated boolean");
        }
        match kind(field) {
            Some("boolean") => actual
                .as_bool()
                .is_some_and(|v| Some(v) == expected.as_bool()),
            Some("number") => numeric(actual, expected).is_some_and(|order| match op {
                "equals" => order == Ordering::Equal,
                "greater" => order == Ordering::Greater,
                "less" => order == Ordering::Less,
                "at_least" => order != Ordering::Less,
                "at_most" => order != Ordering::Greater,
                _ => false,
            }),
            Some("text") => actual.as_str().is_some_and(|a| {
                let a = a.chars().default_case_fold().collect::<String>();
                let b = expected
                    .as_str()
                    .expect("validated text")
                    .chars()
                    .default_case_fold()
                    .collect::<String>();
                match op {
                    "equals" => a == b,
                    "contains" => a.contains(&b),
                    "starts_with" => a.starts_with(&b),
                    "ends_with" => a.ends_with(&b),
                    _ => false,
                }
            }),
            _ => false,
        }
    }
    Ok(walk(value, data))
}
pub(crate) fn describe(value: &Value) -> Result<String, ApiError> {
    validate(value, None)?;
    if let Some(rows) = value["all"].as_array().or_else(|| value["any"].as_array()) {
        let parts = rows
            .iter()
            .map(|v| describe(v).map(|v| format!("({v})")))
            .collect::<Result<Vec<_>, _>>()?;
        return Ok(parts.join(if value.get("all").is_some() {
            " UND "
        } else {
            " ODER "
        }));
    }
    if let Some(row) = value.get("not") {
        return Ok(format!("NICHT ({})", describe(row)?));
    }
    let field = match value["field"].as_str().ok_or_else(invalid)? {
        "item" => "Aktuelle Textzeile",
        "item_index" => "Elementnummer",
        "text" => "Text",
        "filename" => "Dateiname",
        "extension" => "Dateityp",
        "size" => "Dateigröße in Bytes",
        "sender" => "Absender",
        "recipient" => "Empfänger",
        "attachment_names" => "Anhangname",
        "subject" => "Betreff",
        "has_attachment" => "Anhang vorhanden",
        "project_id" => "Projektkennung",
        "project_status" => "Projektstatus",
        "weekday" => "Wochentag (0 = Montag)",
        "hour" => "Stunde",
        "result" => "Ergebnistext",
        "matched" => "KI-Prüfung trifft zu",
        "success" => "Vorheriger Schritt erfolgreich",
        _ => return Err(invalid()),
    };
    let op = match value["op"].as_str().ok_or_else(invalid)? {
        "contains" => "enthält",
        "equals" => "ist gleich",
        "starts_with" => "beginnt mit",
        "ends_with" => "endet mit",
        "exists" => "ist vorhanden",
        "greater" => "ist größer als",
        "less" => "ist kleiner als",
        "at_least" => "ist mindestens",
        "at_most" => "ist höchstens",
        _ => return Err(invalid()),
    };
    let expected = if let Some(v) = value["value"].as_bool() {
        if v { "Ja".into() } else { "Nein".into() }
    } else if let Some(v) = value["value"].as_str() {
        v.into()
    } else {
        crate::file_upload::python_json(&value["value"])
    };
    Ok(format!("{field} {op} {expected}"))
}
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn typed_conditions_keep_unicode_missing_and_large_integer_semantics() {
        let condition = json!({"all":[{"field":"text","op":"contains","value":"STRASSE"},{"field":"matched","op":"exists","value":true},{"not":{"field":"subject","op":"exists","value":true}}]});
        assert_eq!(
            evaluate(&condition, &json!({"text":"Straße","matched":false})).ok(),
            Some(true)
        );
        assert_eq!(
            evaluate(
                &json!({"field":"size","op":"greater","value":9007199254740992.0}),
                &json!({"size":9007199254740993_u64})
            )
            .ok(),
            Some(true)
        );
        assert_eq!(
            evaluate(
                &json!({"field":"size","op":"equals","value":1.0}),
                &json!({"size":1})
            )
            .ok(),
            Some(true)
        );
        assert_eq!(
            evaluate(
                &json!({"field":"size","op":"equals","value":0}),
                &json!({"size":false})
            )
            .ok(),
            Some(false)
        );
        assert!(validate(&json!({"field":"size","op":"contains","value":"1"}), None).is_err());
        assert!(validate(&json!({"any":[]}), None).is_err());
        let available = HashSet::from(["text".into()]);
        assert!(
            validate(
                &json!({"field":"result","op":"exists","value":true}),
                Some(&available)
            )
            .is_err()
        );
        let mut deep = json!({"field":"text","op":"exists","value":true});
        for _ in 0..5 {
            deep = json!({"not":deep});
        }
        assert!(validate(&deep, None).is_err());
    }
}
