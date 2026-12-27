//! Pure source validation admits unfinished selections without granting any source access.
use crate::api::{ApiError, invalid};
use serde_json::Value;
use uuid::Uuid;

pub(crate) fn fields(value: &Value, allowed: &[&str]) -> Result<(), ApiError> {
    if value
        .as_object()
        .is_none_or(|v| v.keys().any(|k| !allowed.contains(&k.as_str())))
    {
        return Err(invalid());
    }
    Ok(())
}
fn identity(value: &Value) -> Result<(), ApiError> {
    let s = value.as_str().ok_or_else(invalid)?;
    if !s.is_empty() {
        s.parse::<Uuid>().map_err(|_| invalid())?;
    }
    Ok(())
}
pub(crate) fn reference(v: &Value) -> Result<(), ApiError> {
    fields(v, &["id", "kind", "revision", "mode"])?;
    v["id"]
        .as_str()
        .ok_or_else(invalid)?
        .parse::<Uuid>()
        .map_err(|_| invalid())?;
    if !matches!(v["kind"].as_str(), Some("note" | "file" | "conversation"))
        || v["revision"].as_i64().is_none_or(|n| n < 1)
        || v.get("mode")
            .is_some_and(|v| !matches!(v.as_str(), Some("reference" | "copy")))
    {
        return Err(invalid());
    }
    Ok(())
}
pub(crate) fn project(v: &Value) -> Result<(), ApiError> {
    fields(v, &["project_id", "revision"])?;
    if let Some(v) = v.get("project_id") {
        identity(v)?;
    }
    if v.get("revision")
        .is_some_and(|v| v.as_i64().is_none_or(|n| n < 0))
    {
        return Err(invalid());
    }
    Ok(())
}
fn zone(value: &Value, limited: bool) -> Result<(), ApiError> {
    let s = value.as_str().ok_or_else(invalid)?;
    if limited
        && (s.is_empty()
            || s.chars().count() > 80
            || s.chars()
                .any(|c| c < ' ' || ('\u{7f}'..='\u{9f}').contains(&c)))
    {
        return Err(invalid());
    }
    jiff::tz::TimeZone::get(s).map_err(|_| invalid())?;
    Ok(())
}
fn clock(v: &Value) -> Result<(), ApiError> {
    fields(v, &["kind", "time", "date", "days", "month_day", "minutes"])?;
    if v.as_object().is_none_or(|v| v.len() != 6)
        || !matches!(
            v["kind"].as_str(),
            Some("once" | "daily" | "weekly" | "monthly" | "interval")
        )
    {
        return Err(invalid());
    }
    let time = v["time"]
        .as_str()
        .filter(|s| s.len() == 5)
        .ok_or_else(invalid)?;
    time.parse::<jiff::civil::Time>().map_err(|_| invalid())?;
    let raw = v["date"].as_str().ok_or_else(invalid)?;
    let day = raw.parse::<jiff::civil::Date>().map_err(|_| invalid())?;
    if !(1..=9999).contains(&day.year()) || day.to_string() != raw {
        return Err(invalid());
    }
    let days = v["days"]
        .as_array()
        .filter(|v| v.len() <= 7)
        .ok_or_else(invalid)?;
    if days
        .iter()
        .any(|v| v.as_i64().is_none_or(|n| !(0..=6).contains(&n)))
        || v["kind"] == "weekly" && days.is_empty()
        || v["month_day"]
            .as_i64()
            .is_none_or(|n| !(1..=31).contains(&n))
        || v["minutes"]
            .as_i64()
            .is_none_or(|n| !(1..=525600).contains(&n))
    {
        return Err(invalid());
    }
    Ok(())
}
fn event(trigger: &Value, source: &str) -> Result<(), ApiError> {
    let kind = trigger["kind"].as_str().ok_or_else(invalid)?;
    let allowed = match kind {
        "message" => &["kind", "account_id", "mailbox", "sender", "sample"][..],
        "calendar" => &[
            "kind",
            "account_id",
            "calendar",
            "calendar_id",
            "timezone",
            "event",
            "minutes",
            "sample",
        ][..],
        "note" => &["kind", "event", "project_id"][..],
        "service" => &["kind", "service_id", "revision", "event", "sample_id"][..],
        _ => return Err(invalid()),
    };
    if source
        != match kind {
            "note" => "file",
            "service" => "text",
            _ => kind,
        }
    {
        return Err(invalid());
    }
    fields(trigger, allowed)?;
    for key in [
        "account_id",
        "calendar_id",
        "service_id",
        "project_id",
        "sample_id",
    ] {
        if let Some(v) = trigger.get(key).filter(|v| !v.is_null()) {
            identity(v)?;
        }
    }
    for key in ["mailbox", "sender", "calendar", "event"] {
        if trigger.get(key).is_some_and(|v| {
            v.as_str()
                .is_none_or(|s| s.chars().count() > 2000 || s.chars().any(|c| c < ' '))
        }) {
            return Err(invalid());
        }
    }
    if kind == "note"
        && trigger
            .get("event")
            .is_some_and(|v| !matches!(v.as_str(), Some("created" | "changed")))
    {
        return Err(invalid());
    }
    if kind == "calendar" {
        if trigger["calendar_id"]
            .as_str()
            .is_some_and(|s| !s.is_empty())
            && ["account_id", "calendar"]
                .iter()
                .any(|key| trigger[*key].as_str().is_some_and(|s| !s.is_empty()))
        {
            return Err(invalid());
        }
        if let Some(v) = trigger.get("timezone") {
            zone(v, false)?;
        }
        if trigger
            .get("event")
            .is_some_and(|v| !matches!(v.as_str(), Some("created" | "changed" | "upcoming")))
            || trigger
                .get("minutes")
                .is_some_and(|v| v.as_i64().is_none_or(|n| !(0..=10080).contains(&n)))
        {
            return Err(invalid());
        }
    }
    if trigger
        .get("revision")
        .is_some_and(|v| v.as_i64().is_none_or(|n| n < 0))
    {
        return Err(invalid());
    }
    if let Some(sample) = trigger.get("sample").filter(|v| !v.is_null()) {
        let keys = if kind == "message" {
            &["uid", "validity"]
        } else {
            &["uid", "start"]
        };
        fields(sample, keys)?;
        if sample.as_object().is_none_or(|v| v.len() != 2) {
            return Err(invalid());
        }
        if kind == "message" {
            if sample["uid"]
                .as_u64()
                .is_none_or(|n| n == 0 || n > u32::MAX as u64)
                || sample["validity"]
                    .as_str()
                    .is_none_or(|s| s.is_empty() || !s.bytes().all(|c| c.is_ascii_digit()))
            {
                return Err(invalid());
            }
        } else if keys
            .iter()
            .any(|k| sample[*k].as_str().is_none_or(|s| s.chars().count() > 500))
        {
            return Err(invalid());
        }
    }
    Ok(())
}
pub(crate) fn validate(source: &Value) -> Result<(), ApiError> {
    let kind = source["kind"].as_str().ok_or_else(invalid)?;
    let allowed = match kind {
        "text" => &["kind", "text", "trigger", "blocks"][..],
        "message" => &[
            "kind",
            "text",
            "sender",
            "recipient",
            "subject",
            "attachment_names",
            "has_attachment",
            "trigger",
            "blocks",
        ][..],
        "calendar" => &["kind", "text", "subject", "trigger", "blocks"][..],
        "file" => &["kind", "ref", "trigger", "blocks"][..],
        "project" => &["kind", "project_id", "revision", "trigger", "blocks"][..],
        _ => return Err(invalid()),
    };
    fields(source, allowed)?;
    for (key, v) in source.as_object().ok_or_else(invalid)? {
        match key.as_str() {
            "kind" | "trigger" | "blocks" => {}
            "ref" => {
                if !v.is_null() {
                    reference(v)?;
                }
            }
            "project_id" => identity(v)?,
            "revision" => {
                if v.as_i64().is_none_or(|n| n < 0) {
                    return Err(invalid());
                }
            }
            "has_attachment" => {
                if !v.is_boolean() {
                    return Err(invalid());
                }
            }
            _ => {
                if v.as_str()
                    .is_none_or(|s| key != "text" && s.chars().count() > 8000 || s.contains('\0'))
                {
                    return Err(invalid());
                }
            }
        }
    }
    if let Some(blocks) = source.get("blocks") {
        crate::code_content::validate(blocks)?;
    }
    let Some(trigger) = source.get("trigger") else {
        return Ok(());
    };
    let event_kind = trigger["kind"].as_str().ok_or_else(invalid)?;
    match event_kind {
        "message" | "calendar" | "note" | "service" => event(trigger, kind)?,
        "clock" => {
            fields(trigger, &["kind", "clock", "timezone"])?;
            clock(&trigger["clock"])?;
            if let Some(v) = trigger.get("timezone") {
                zone(v, true)?;
            }
        }
        "folder" => {
            fields(
                trigger,
                &["kind", "folder_id", "revision", "event", "recursive"],
            )?;
            let id = trigger["folder_id"].as_str().ok_or_else(invalid)?;
            let revision = trigger["revision"].as_i64().ok_or_else(invalid)?;
            if kind != "file"
                || revision < 0
                || id.is_empty() && revision != 0
                || !id.is_empty() && revision < 1
                || trigger
                    .get("event")
                    .is_some_and(|v| !matches!(v.as_str(), Some("any" | "created" | "changed")))
                || trigger.get("recursive").is_some_and(|v| !v.is_boolean())
            {
                return Err(invalid());
            }
            identity(&trigger["folder_id"])?;
            if !source["ref"].is_null() && source["ref"]["kind"] != "file" {
                return Err(invalid());
            }
        }
        "file" | "project" => {
            fields(
                trigger,
                if event_kind == "project" {
                    &["kind", "event"]
                } else {
                    &["kind"]
                },
            )?;
            if kind != event_kind
                || event_kind == "project"
                    && trigger.get("event").is_some_and(|v| {
                        !matches!(
                            v.as_str(),
                            Some("any" | "task_status" | "task_created" | "material")
                        )
                    })
                || kind == "file" && !source["ref"].is_null() && source["ref"]["kind"] != "file"
            {
                return Err(invalid());
            }
        }
        _ => return Err(invalid()),
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    use serde_json::json;

    #[test]
    fn a_clock_may_start_every_minute_and_not_in_none() {
        let clock = |minutes: i64| json!({"kind":"interval","time":"08:00","date":"2030-01-01","days":[0],"month_day":1,"minutes":minutes});
        assert!(super::clock(&clock(1)).is_ok() && super::clock(&clock(525600)).is_ok());
        assert!(super::clock(&clock(0)).is_err() && super::clock(&clock(-1)).is_err());
        assert!(super::clock(&clock(525601)).is_err());
    }
}
