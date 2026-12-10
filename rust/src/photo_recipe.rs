//! Validate the existing recipe contract and preserve its stored defaults and receipt bytes.
use crate::api::{ApiError, invalid};
use serde_json::{Value, json};

fn number(value: &Value, key: &str, min: f64, max: f64) -> Result<f64, ApiError> {
    let value = match &value[key] {
        Value::Number(v) => v.as_f64(),
        Value::String(v) => v.trim().parse::<f64>().ok(),
        Value::Bool(v) => Some(u8::from(*v) as f64),
        _ => None,
    };
    value
        .filter(|v| v.is_finite() && *v >= min && *v <= max)
        .ok_or_else(invalid)
}

fn boolean(value: &Value) -> Result<bool, ApiError> {
    match value {
        Value::Bool(v) => Ok(*v),
        Value::Number(v) if v.as_f64() == Some(0.0) => Ok(false),
        Value::Number(v) if v.as_f64() == Some(1.0) => Ok(true),
        Value::String(v) => match v.to_ascii_lowercase().as_str() {
            "true" | "t" | "yes" | "y" | "on" | "1" => Ok(true),
            "false" | "f" | "no" | "n" | "off" | "0" => Ok(false),
            _ => Err(invalid()),
        },
        _ => Err(invalid()),
    }
}

/// The operations that load an editing model (about 2 GiB and, for an upscale, minutes). Every other edit (turn, crop,
/// colours, mask brush) is plain raster work.
pub(crate) fn loads_model(operation: Option<&str>) -> bool {
    matches!(operation, Some("cutout" | "upscale" | "restore"))
}

pub(crate) fn stored(value: &Value) -> Result<Value, ApiError> {
    let object = value.as_object().ok_or_else(invalid)?;
    if object.keys().any(|k| {
        !matches!(
            k.as_str(),
            "rotation"
                | "x"
                | "y"
                | "width"
                | "height"
                | "brightness"
                | "contrast"
                | "saturation"
                | "flip_horizontal"
                | "warmth"
                | "straighten"
                | "operation"
                | "marks"
                | "scale"
                | "strength"
        )
    }) {
        return Err(invalid());
    }
    let mut result = json!({"rotation":0,"x":0,"y":0,"width":100,"height":100,"brightness":0,"contrast":0,"saturation":0});
    for (key, min, max) in [
        ("x", 0.0, 100.0),
        ("y", 0.0, 100.0),
        ("width", 0.0, 100.0),
        ("height", 0.0, 100.0),
        ("brightness", -50.0, 50.0),
        ("contrast", -50.0, 50.0),
        ("saturation", -100.0, 100.0),
        ("warmth", -50.0, 50.0),
        ("straighten", -15.0, 15.0),
        ("strength", 0.0, 1.0),
    ] {
        if object.contains_key(key) {
            result[key] = json!(number(value, key, min, max)?);
        }
    }
    if object.contains_key("rotation") {
        let rotation = number(value, "rotation", 0.0, 3.0)?;
        if rotation.fract() != 0.0
            || value["rotation"]
                .as_str()
                .is_some_and(|s| s.contains(['e', 'E']))
        {
            return Err(invalid());
        }
        result["rotation"] = json!(rotation as u64);
    }
    let operation = object.get("operation").map_or(Ok("basic"), |v| {
        v.as_str()
            .filter(|s| matches!(*s, "basic" | "cutout" | "upscale" | "restore" | "mask"))
            .ok_or_else(invalid)
    })?;
    let flip = object.get("flip_horizontal").map_or(Ok(false), boolean)?;
    result["flip_horizontal"] = json!(flip);
    if let Some(v) = object.get("scale") {
        if !matches!(v.as_f64(), Some(2.0 | 4.0)) {
            return Err(invalid());
        }
        result["scale"] = json!(v.as_f64().ok_or_else(invalid)? as u8);
    }
    if result["x"].as_f64().expect("validated") >= 100.0
        || result["y"].as_f64().expect("validated") >= 100.0
        || result["width"].as_f64().expect("validated") <= 0.0
        || result["height"].as_f64().expect("validated") <= 0.0
        || result["x"].as_f64().expect("validated") + result["width"].as_f64().expect("validated")
            > 100.0
        || result["y"].as_f64().expect("validated") + result["height"].as_f64().expect("validated")
            > 100.0
    {
        return Err(invalid());
    }
    let marks = object.get("marks").map_or(Ok(Vec::new()), |v| {
        v.as_array()
            .filter(|v| v.len() <= 1000)
            .cloned()
            .ok_or_else(invalid)
    })?;
    let mut normalized = Vec::with_capacity(marks.len());
    for mark in marks {
        if mark.as_object().is_none_or(|o| {
            o.len() != 4
                || o.keys()
                    .any(|k| !matches!(k.as_str(), "x" | "y" | "radius" | "visible"))
        }) {
            return Err(invalid());
        }
        normalized.push(json!({"x":number(&mark,"x",0.0,100.0)?,"y":number(&mark,"y",0.0,100.0)?,"radius":number(&mark,"radius",0.1,10.0)?,"visible":boolean(&mark["visible"])?}));
    }
    if normalized.is_empty() == (operation == "mask") {
        return Err(invalid());
    }
    if operation != "basic"
        && (flip
            || result["rotation"] != 0
            || [
                "x",
                "y",
                "brightness",
                "contrast",
                "saturation",
                "warmth",
                "straighten",
            ]
            .iter()
            .any(|k| result[k].as_f64().is_some_and(|v| v != 0.0))
            || result["width"].as_f64() != Some(100.0)
            || result["height"].as_f64() != Some(100.0))
    {
        return Err(invalid());
    }
    let fields = result.as_object_mut().expect("constructed object");
    for key in ["warmth", "straighten"] {
        if fields.get(key).is_none_or(|v| v.as_f64() == Some(0.0)) {
            fields.remove(key);
        }
    }
    if !flip {
        fields.remove("flip_horizontal");
    }
    if !normalized.is_empty() {
        fields.insert("marks".into(), json!(normalized));
    }
    if operation == "basic" {
        fields.remove("scale");
        fields.remove("strength");
    } else {
        fields.insert("operation".into(), json!(operation));
        fields.entry("scale").or_insert(json!(2));
        fields.entry("strength").or_insert(json!(0.5));
    }
    Ok(result)
}
