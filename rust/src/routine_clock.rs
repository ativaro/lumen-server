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
        && int("minutes", 1..=525600)
}

/// A time as Python's `isoformat` writes it; stored keys and digests are built from this form.
pub(crate) fn timestamp(time: Timestamp, zone: jiff::tz::TimeZone) -> String {
    let value = time.to_zoned_datetime(zone);
    let civil = value.datetime().to_string();
    let civil = if let Some((whole, fraction)) = civil.split_once('.') {
        format!("{whole}.{:0<6}", &fraction[..fraction.len().min(6)])
    } else {
        civil
    };
    let offset = value.offset().seconds();
    let seconds = offset.unsigned_abs();
    let mut result = format!(
        "{civil}{}{:02}:{:02}",
        if offset < 0 { '-' } else { '+' },
        seconds / 3600,
        seconds / 60 % 60
    );
    if !seconds.is_multiple_of(60) {
        result.push_str(&format!(":{:02}", seconds % 60));
    }
    result
}

/// A stored routine whose own schedule `next` reads but cannot parse (a pattern saved under older rules).
pub(crate) fn schedule_unreadable(row: &Value) -> bool {
    row["trigger"] == "schedule" && row["cron"].as_str().is_none_or(|v| cron(v).is_err())
}

pub(crate) fn next(row: &Value, now: Timestamp) -> Result<Option<Timestamp>, ApiError> {
    let timezone = zone(row)?;
    // A wake that waits for a computer or a command has no time of its own: the clock keeps looking.
    if matches!(
        row["trigger"].as_str(),
        Some("computer.back" | "command.done")
    ) {
        return Ok(Some(
            now.checked_add(SignedDuration::from_secs(15))
                .map_err(|_| invalid())?,
        ));
    }
    // A once-only wake has its one start and no next one; one that waits for news keeps looking until it came.
    let waits = row["trigger"]
        .as_str()
        .is_some_and(|trigger| crate::routine_jobs::ARRIVALS.contains(&trigger));
    if row["trigger"] == "external" || row["once"] == true && !waits {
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
        let zone = TimeZone::get("Europe/Zurich").unwrap();
        for (clock, start, expected) in [
            (
                json!({"kind":"daily","time":"02:30"}),
                "2026-03-28T12:00:00Z",
                "2026-03-30T00:30:00Z",
            ),
            (
                json!({"kind":"daily","time":"02:30"}),
                "2026-10-25T00:30:00Z",
                "2026-10-26T01:30:00Z",
            ),
            (
                json!({"kind":"monthly","time":"09:00","month_day":31}),
                "2026-04-01T00:00:00Z",
                "2026-05-31T07:00:00Z",
            ),
        ] {
            assert_eq!(
                code_starts(&clock, point(start), &zone, 1).ok(),
                Some(vec![point(expected)]),
                "{clock}"
            );
        }
    }
    #[test]
    fn a_saved_clock_may_start_every_minute_and_not_in_none() {
        let clock = |minutes: i64| json!({"kind":"interval","time":"08:00","date":"2030-01-01","days":[0],"month_day":1,"minutes":minutes});
        assert!(valid_clock(&clock(1)) && valid_clock(&clock(525600)));
        assert!(
            !valid_clock(&clock(0)) && !valid_clock(&clock(-1)) && !valid_clock(&clock(525601))
        );
    }
}
