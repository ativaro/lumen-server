//! Shared wall-clock scheduling for stored routines and Code clocks.
use crate::api::{ApiError, invalid};
use croner::{
    Cron,
    parser::{CronParser, Seconds, Year},
};
use jiff::{
    SignedDuration, Span, Timestamp,
    civil::{Date, Time},
    tz::{AmbiguousOffset, TimeZone},
};
use serde_json::Value;

pub(crate) fn cron(pattern: &str) -> Result<Cron, ApiError> {
    let mut fields: Vec<String> = pattern.split_whitespace().map(str::to_owned).collect();
    if fields.len() != 5 {
        return Err(invalid());
    }
    // croniter spells the last weekday L5; Croner spells it 5#L.
    fields[4] = fields[4]
        .split(',')
        .map(|item| {
            let value = item.to_ascii_uppercase();
            match value.strip_prefix('L') {
                Some(day) if day.len() == 1 && day.as_bytes()[0].is_ascii_digit() => {
                    format!("{day}#L")
                }
                _ => value,
            }
        })
        .collect::<Vec<_>>()
        .join(",");
    CronParser::builder()
        .seconds(Seconds::Disallowed)
        .year(Year::Disallowed)
        .sloppy_ranges(true)
        .build()
        .parse(&fields.join(" "))
        .map_err(|_| invalid())
}

pub(crate) fn zone(row: &Value) -> Result<TimeZone, ApiError> {
    TimeZone::get(row["timezone"].as_str().ok_or_else(invalid)?).map_err(|_| invalid())
}

fn number(row: &Value, key: &str) -> Result<i64, ApiError> {
    row[key].as_i64().ok_or_else(invalid)
}

fn wall(zone: &TimeZone, day: Date, time: Time) -> Result<Option<Timestamp>, ApiError> {
    let at = zone.to_ambiguous_timestamp(day.to_datetime(time));
    if matches!(at.offset(), AmbiguousOffset::Gap { .. }) {
        return Ok(None);
    }
    Ok(Some(at.earlier().map_err(|_| invalid())?))
}

/// Python-compatible calendar starts for one validated Code clock.
pub(crate) fn code_starts(
    clock: &Value,
    now: Timestamp,
    zone: &TimeZone,
    count: usize,
) -> Result<Vec<Timestamp>, ApiError> {
    if clock["kind"] == "manual" {
        return Ok(vec![]);
    }
    if clock["kind"] == "interval" {
        return (1..=count as i64)
            .map(|i| {
                now.checked_add(SignedDuration::from_secs(
                    number(clock, "minutes")? * 60 * i,
                ))
                .map_err(|_| invalid())
            })
            .collect();
    }
    let time = clock["time"]
        .as_str()
        .ok_or_else(invalid)?
        .parse::<Time>()
        .map_err(|_| invalid())?;
    if clock["kind"] == "once" {
        let day = clock["date"]
            .as_str()
            .ok_or_else(invalid)?
            .parse::<Date>()
            .map_err(|_| invalid())?;
        return Ok(wall(zone, day, time)?
            .filter(|v| *v > now)
            .into_iter()
            .collect());
    }
    if !matches!(clock["kind"].as_str(), Some("daily" | "weekly" | "monthly")) {
        return Err(invalid());
    }
    let today = now.to_zoned_datetime(zone.clone()).date();
    let mut result = Vec::new();
    for offset in 0..370 {
        let day = today
            .checked_add(Span::new().days(offset))
            .map_err(|_| invalid())?;
        if clock["kind"] == "weekly"
            && !clock["days"]
                .as_array()
                .ok_or_else(invalid)?
                .iter()
                .any(|v| v.as_i64() == Some(i64::from(day.weekday().to_monday_zero_offset())))
        {
            continue;
        }
        if clock["kind"] == "monthly" && number(clock, "month_day")? != i64::from(day.day()) {
            continue;
        }
        if let Some(value) = wall(zone, day, time)?.filter(|v| *v > now) {
            result.push(value);
            if result.len() == count {
                break;
            }
        }
    }
    Ok(result)
}

/// The saved clock shape accepted by Code plans and their scheduler.
pub(crate) fn valid_clock(clock: &Value) -> bool {
    let Some(fields) = clock.as_object() else {
        return false;
    };
    let mut keys = fields.keys().map(String::as_str).collect::<Vec<_>>();
    keys.sort_unstable();
    let int = |key: &str, range: std::ops::RangeInclusive<i64>| {
        clock[key].is_i64() && clock[key].as_i64().is_some_and(|v| range.contains(&v))
    };
    let time = clock["time"].as_str().is_some_and(|v| {
        v.chars().count() == 5 && v.parse::<Time>().is_ok_and(|t| t.second() == 0)
    });
    let date = clock["date"]
        .as_str()
        .is_some_and(|v| v.parse::<Date>().is_ok_and(|d| d.to_string() == v));
    keys == ["date", "days", "kind", "minutes", "month_day", "time"]
        && matches!(
            clock["kind"].as_str(),
            Some("manual" | "once" | "daily" | "weekly" | "monthly" | "interval")
        )
        && time
        && date
        && clock["days"].as_array().is_some_and(|days| {
            days.len() <= 7
                && days
                    .iter()
                    .all(|d| d.is_i64() && d.as_i64().is_some_and(|v| (0..=6).contains(&v)))
                && !(clock["kind"] == "weekly" && days.is_empty())
        })
        && int("month_day", 1..=31)
        && int("minutes", 15..=525600)
}

/// A stored routine whose own schedule `next` reads but cannot parse (a pattern saved under older rules).
pub(crate) fn schedule_unreadable(row: &Value) -> bool {
    row.get("code_plan").and_then(|v| v.get("clock")).is_none()
        && row["watch_project"] != true
        && row["trigger"] == "schedule"
        && row["cron"].as_str().is_none_or(|v| cron(v).is_err())
}

pub(crate) fn next(row: &Value, now: Timestamp) -> Result<Option<Timestamp>, ApiError> {
    let timezone = zone(row)?;
    if let Some(clock) = row.get("code_plan").and_then(|v| v.get("clock")) {
        return Ok(code_starts(clock, now, &timezone, 1)?.into_iter().next());
    }
    if row["watch_project"] == true {
        let periodic = now
            .checked_add(SignedDuration::from_secs(
                number(row, "interval_minutes")? * 60,
            ))
            .map_err(|_| invalid())?;
        let review = row["next_review_at"]
            .as_str()
            .map(str::parse::<Timestamp>)
            .transpose()
            .map_err(|_| invalid())?;
        return Ok(Some(review.map_or(periodic, |v| v.max(now).min(periodic))));
    }
    if row["trigger"] == "external" {
        return Ok(None);
    }
    if row["trigger"] == "schedule" {
        let pattern = cron(row["cron"].as_str().ok_or_else(invalid)?)?;
        return Ok(Some(
            pattern
                .find_next_occurrence(&now.to_zoned_datetime(timezone), false)
                .map_err(|_| invalid())?
                .timestamp(),
        ));
    }
    let seconds = if row["trigger"] == "interval" {
        number(row, "interval_minutes")? * 60
    } else {
        15
    };
    Ok(Some(
        now.checked_add(SignedDuration::from_secs(seconds))
            .map_err(|_| invalid())?,
    ))
}

pub(crate) fn quiet(row: &Value, now: Timestamp) -> Result<Option<Timestamp>, ApiError> {
    let timezone = zone(row)?;
    let local = now.to_zoned_datetime(timezone.clone()).datetime();
    let (start, end) = (number(row, "quiet_start")?, number(row, "quiet_end")?);
    let hour = i64::from(local.hour());
    if start == end
        || !(if start < end {
            start <= hour && hour < end
        } else {
            hour >= start || hour < end
        })
    {
        return Ok(None);
    }
    let mut wake = local
        .with()
        .hour(i8::try_from(end).map_err(|_| invalid())?)
        .minute(0)
        .second(0)
        .subsec_nanosecond(0)
        .build()
        .map_err(|_| invalid())?;
    if wake <= local {
        wake = wake
            .checked_add(Span::new().days(1))
            .map_err(|_| invalid())?;
    }
    Ok(Some(
        timezone
            .to_ambiguous_timestamp(wake)
            .compatible()
            .map_err(|_| invalid())?,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn scheduled(pattern: &str) -> Value {
        json!({"timezone":"Europe/Zurich","trigger":"schedule","cron":pattern})
    }
    fn point(text: &str) -> Timestamp {
        text.parse().unwrap()
    }
    #[test]
    fn current_cron_forms_keep_their_next_dates() {
        for (pattern, start, expected) in [
            ("0 9 * * *", "2026-11-08T08:00:00Z", "2026-11-09T08:00:00Z"),
            (
                "0/15 * * * *",
                "2026-11-08T08:01:00Z",
                "2026-11-08T08:15:00Z",
            ),
            (
                "0 9 * * MON-FRI",
                "2026-11-07T08:00:00Z",
                "2026-11-09T08:00:00Z",
            ),
            ("0 2 L * *", "2026-11-08T08:00:00Z", "2026-11-30T01:00:00Z"),
            ("0 9 * * L5", "2026-11-08T08:00:00Z", "2026-11-27T08:00:00Z"),
            ("15 2 * * *", "2026-03-28T12:00:00Z", "2026-03-29T01:00:00Z"),
        ] {
            assert_eq!(
                next(&scheduled(pattern), point(start)).ok().flatten(),
                Some(point(expected)),
                "{pattern}"
            );
        }
    }
    #[test]
    fn daylight_overlap_runs_a_fixed_schedule_once() {
        let row = scheduled("15 2 * * *");
        let first = next(&row, point("2026-10-24T12:00:00Z"))
            .ok()
            .flatten()
            .unwrap();
        assert_eq!(first, point("2026-10-25T00:15:00Z"));
        assert_eq!(
            next(&row, first).ok().flatten(),
            Some(point("2026-10-26T01:15:00Z"))
        );
    }
    #[test]
    fn code_clock_skips_missing_dates_and_does_not_repeat_fold() {
        let mut row = json!({"timezone":"Europe/Zurich","code_plan":{"clock":{"kind":"daily","time":"02:30"}}});
        assert_eq!(
            next(&row, point("2026-03-28T12:00:00Z")).ok().flatten(),
            Some(point("2026-03-30T00:30:00Z"))
        );
        assert_eq!(
            next(&row, point("2026-10-25T00:30:00Z")).ok().flatten(),
            Some(point("2026-10-26T01:30:00Z"))
        );
        row["code_plan"]["clock"] = json!({"kind":"monthly","time":"09:00","month_day":31});
        assert_eq!(
            next(&row, point("2026-04-01T00:00:00Z")).ok().flatten(),
            Some(point("2026-05-31T07:00:00Z"))
        );
    }
    #[test]
    fn quiet_window_crosses_midnight_and_moves_out_of_spring_gap() {
        let row = json!({"timezone":"Europe/Zurich","quiet_start":22,"quiet_end":2});
        assert_eq!(
            quiet(&row, point("2026-03-28T22:00:00Z")).ok().flatten(),
            Some(point("2026-03-29T01:00:00Z"))
        );
        assert_eq!(
            quiet(&row, point("2026-03-29T12:00:00Z")).ok().flatten(),
            None
        );
    }
}
