//! Expansion of Lumen's four structured recurrence kinds, using the system timezone database.
use crate::api::{ApiError, invalid};
use axum::http::StatusCode;
use jiff::{
    SignedDuration, Span, Timestamp,
    civil::{Date, DateTime},
    tz::{AmbiguousOffset, Offset, TimeZone},
};
use serde_json::{Value, json};

fn range_error() -> ApiError {
    ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Zeitpunkt außerhalb des unterstützten Kalenderbereichs.",
    )
}

pub(crate) fn iso(timestamp: Timestamp, offset: Offset) -> String {
    if timestamp.subsec_nanosecond() == 0 {
        timestamp.display_with_offset(offset).to_string()
    } else {
        format!("{:.6}", timestamp.display_with_offset(offset))
    }
}

fn parsed(value: &Value) -> Result<(DateTime, Option<(Timestamp, Offset)>), ApiError> {
    let input = crate::note_capture::local_time(value)?;
    let day = Date::new(
        input.date.year as i16,
        input.date.month as i8,
        input.date.day as i8,
    )
    .map_err(|_| range_error())?;
    let dt = day.at(
        input.time.hour as i8,
        input.time.minute as i8,
        input.time.second as i8,
        input.time.microsecond as i32 * 1000,
    );
    if value.as_str().is_some_and(|s| s.len() == 10) {
        return Ok((dt, None));
    }
    let offset = Offset::from_seconds(input.time.tz_offset.ok_or_else(invalid)?)
        .map_err(|_| range_error())?;
    Ok((
        dt,
        Some((offset.to_timestamp(dt).map_err(|_| range_error())?, offset)),
    ))
}

pub(crate) fn window(
    start: Date,
    end: Date,
    zone: &TimeZone,
) -> Result<(Timestamp, Timestamp), ApiError> {
    let days = start.duration_until(end).as_secs() / 86400;
    if !(1..=366).contains(&days) {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte einen Zeitraum von höchstens einem Jahr wählen.",
        ));
    }
    let at = |date: Date| {
        zone.to_ambiguous_timestamp(date.at(0, 0, 0, 0))
            .compatible()
            .map_err(|_| range_error())
    };
    Ok((at(start)?, at(end)?))
}

fn occurrence(
    timestamp: Timestamp,
    ending: Timestamp,
    offset: Offset,
    end_offset: Offset,
    sequence: i64,
    count: Option<i64>,
) -> Value {
    json!({"start":iso(timestamp,offset),"end":iso(ending,end_offset),"occurrence_key":iso(timestamp,Offset::UTC),"series_sequence":sequence,"series_remaining":count.map(|n|n-sequence+1)})
}

pub(crate) fn expanded(
    spec: &Value,
    start: Date,
    end: Date,
    display_zone: &TimeZone,
) -> Result<Vec<Value>, ApiError> {
    expand(spec, start, end, display_zone, None, None)
}

/// The first actual start at or after "from". A moved time can land on either
/// side of the next regular time, even outside the week of its original key.
pub(crate) fn next(spec: &Value, from: Timestamp) -> Result<Option<Value>, ApiError> {
    let zone = TimeZone::get(spec["timezone"].as_str().unwrap_or("UTC")).map_err(|_| invalid())?;
    let day = zone
        .to_datetime(from)
        .date()
        .yesterday()
        .map_err(|_| range_error())?;
    let last = Date::new(9998, 12, 31).map_err(|_| range_error())?;
    let mut best = expand(spec, day, last, &zone, None, Some(from))?
        .into_iter()
        .next();
    let stamp = |time: &Value| time["start"].as_str()?.parse::<Timestamp>().ok();
    for (key, change) in spec["_exceptions"].as_object().into_iter().flatten() {
        let event = &change["event"];
        if change["cancelled"] != true
            && let Some(at) = stamp(event)
            && at >= from
            && best.as_ref().and_then(stamp).is_none_or(|next| at < next)
        {
            best = Some(json!({"start":event["start"],"end":event["end"],
                "occurrence_key":key,"series_sequence":change["sequence"]}));
        }
    }
    Ok(best)
}

fn expand(
    spec: &Value,
    start: Date,
    end: Date,
    display_zone: &TimeZone,
    wanted: Option<&std::collections::HashSet<i64>>,
    from: Option<Timestamp>,
) -> Result<Vec<Value>, ApiError> {
    let (original, first) = parsed(&spec["start"])?;
    let (original_end, last) = parsed(&spec["end"])?;
    if first.is_some() != last.is_some() || original.year() < 1 || original_end.year() < 1 {
        return Err(invalid());
    }
    let all_day = first.is_none();
    let zone = if all_day {
        TimeZone::UTC
    } else {
        TimeZone::get(spec["timezone"].as_str().unwrap_or("UTC")).map_err(|_| invalid())?
    };
    // Numbered times and the next one are looked for past the year a window may span.
    let (lower, upper) = if wanted.is_some() || from.is_some() {
        (
            zone.to_ambiguous_timestamp(start.at(0, 0, 0, 0))
                .earlier()
                .map_err(|_| range_error())?,
            zone.to_ambiguous_timestamp(end.at(0, 0, 0, 0))
                .earlier()
                .map_err(|_| range_error())?,
        )
    } else {
        window(start, end, if all_day { &zone } else { display_zone })?
    };
    let base = first.map_or(original, |(ts, _)| zone.to_datetime(ts));
    let finish = last.map_or(original_end, |(ts, _)| zone.to_datetime(ts));
    let mut duration = base.duration_until(finish);
    let elapsed = !all_day && duration <= SignedDuration::ZERO;
    if elapsed {
        let ((begin, _), (end, _)) = first.zip(last).ok_or_else(invalid)?;
        duration = begin.duration_until(end);
    }
    if duration <= SignedDuration::ZERO {
        return Err(invalid());
    }
    let repeat = spec["repeat"].as_str().unwrap_or("none");
    let recurrence = &spec["recurrence"];
    let count = recurrence["count"].as_i64();
    if count.is_some_and(|n| !(1..=10000).contains(&n)) {
        return Err(invalid());
    }
    if repeat == "none" {
        return if let Some(((ts, offset), (ending, end_offset))) = first.zip(last) {
            Ok(if ts < upper && ending > lower {
                vec![occurrence(ts, ending, offset, end_offset, 1, count)]
            } else {
                vec![]
            })
        } else {
            Ok(if original.date() < end && original_end.date() > start {
                vec![
                    json!({"start":original.date().to_string(),"end":original_end.date().to_string(),"occurrence_key":original.date().to_string(),"series_sequence":1,"series_remaining":count}),
                ]
            } else {
                vec![]
            })
        };
    }
    if !matches!(repeat, "daily" | "weekly" | "monthly" | "yearly") || base.year() < 1900 {
        return Err(invalid());
    }
    let interval = recurrence["interval"].as_i64().unwrap_or(1);
    if !(1..=366).contains(&interval) {
        return Err(invalid());
    }
    let until = recurrence["until"]
        .as_str()
        .map(|s| s.parse::<Date>())
        .transpose()
        .map_err(|_| invalid())?;
    let mut weekdays = recurrence["weekdays"]
        .as_array()
        .map(|v| {
            v.iter()
                .map(|d| {
                    d.as_i64()
                        .filter(|d| (0..=6).contains(d))
                        .ok_or_else(invalid)
                })
                .collect::<Result<Vec<_>, _>>()
        })
        .transpose()?
        .unwrap_or_default();
    weekdays.sort_unstable();
    if weekdays.is_empty() {
        weekdays.push(i64::from(base.weekday().to_monday_zero_offset()));
    }
    let monday = base
        .date()
        .checked_add(Span::new().days(-i64::from(base.weekday().to_monday_zero_offset())))
        .map_err(|_| range_error())?;
    let later_fold = first.is_some_and(|(ts, _)| {
        zone.to_ambiguous_timestamp(base)
            .earlier()
            .is_ok_and(|early| early != ts)
    });
    let last_wanted = wanted.and_then(|wanted| wanted.iter().max().copied());
    let mut result = Vec::new();
    let mut sequence = 0;
    let mut steps = 0;
    let horizon = until.map_or(zone.to_datetime(upper).date(), |until| {
        until.min(zone.to_datetime(upper).date())
    });
    // Invalid month dates do not consume COUNT; neither do nonexistent spring-forward times.
    for cycle in 0..100000_i64 {
        let dates: Vec<Option<Date>> = match repeat {
            "daily" => {
                let Ok(date) = base.date().checked_add(Span::new().days(cycle * interval)) else {
                    return Ok(result);
                };
                vec![Some(date)]
            }
            "weekly" => {
                let Ok(week) = monday.checked_add(Span::new().days(cycle * interval * 7)) else {
                    return Ok(result);
                };
                if week > horizon {
                    return Ok(result);
                }
                weekdays
                    .iter()
                    .map(|day| week.checked_add(Span::new().days(*day)).ok())
                    .collect()
            }
            "monthly" => {
                let month =
                    i64::from(base.year()) * 12 + i64::from(base.month()) - 1 + cycle * interval;
                if month > i64::from(horizon.year()) * 12 + i64::from(horizon.month()) - 1 {
                    return Ok(result);
                }
                vec![Date::new((month / 12) as i16, (month % 12 + 1) as i8, base.day()).ok()]
            }
            _ => {
                let year = i64::from(base.year()) + cycle * interval;
                if year > i64::from(horizon.year()) {
                    return Ok(result);
                }
                vec![Date::new(year as i16, base.month(), base.day()).ok()]
            }
        };
        for date in dates.into_iter().flatten() {
            if date > horizon {
                return Ok(result);
            }
            let candidate = date.to_datetime(base.time());
            if candidate < base {
                continue;
            }
            let ambiguous = zone.to_ambiguous_timestamp(candidate);
            if steps >= 100000 {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Diese Serie ist für den gewählten Zeitraum zu aufwändig.",
                ));
            }
            steps += 1;
            if matches!(ambiguous.offset(), AmbiguousOffset::Gap { .. }) {
                continue;
            }
            let ts = if later_fold {
                ambiguous.later()
            } else {
                ambiguous.earlier()
            }
            .map_err(|_| range_error())?;
            if ts > upper {
                return Ok(result);
            }
            sequence += 1;
            if count.is_some_and(|count| sequence > count) {
                return Ok(result);
            }
            let ending = if elapsed {
                ts.checked_add(duration).map_err(|_| range_error())?
            } else {
                let local_end = candidate.checked_add(duration).map_err(|_| range_error())?;
                // Python wall-clock addition resets fold to zero and normalizes gaps forward.
                let offset = match zone.to_ambiguous_timestamp(local_end).offset() {
                    AmbiguousOffset::Unambiguous { offset } => offset,
                    AmbiguousOffset::Gap { before, .. } | AmbiguousOffset::Fold { before, .. } => {
                        before
                    }
                };
                offset.to_timestamp(local_end).map_err(|_| range_error())?
            };
            if ts >= upper || ending <= lower {
                continue;
            }
            let value = if all_day {
                json!({"start":date.to_string(),"end":zone.to_datetime(ending).date().to_string(),"occurrence_key":date.to_string(),"series_sequence":sequence,"series_remaining":count.map(|n|n-sequence+1)})
            } else {
                occurrence(
                    ts,
                    ending,
                    zone.to_offset(ts),
                    zone.to_offset(ending),
                    sequence,
                    count,
                )
            };
            if let Some(from) = from {
                let replaced = value["occurrence_key"]
                    .as_str()
                    .is_some_and(|key| spec["_exceptions"].get(key).is_some());
                if ts >= from && !replaced {
                    return Ok(vec![value]);
                }
                continue;
            }
            if wanted.is_none_or(|wanted| wanted.contains(&sequence)) {
                result.push(value);
            }
            if last_wanted == Some(sequence) {
                return Ok(result);
            }
            if result.len() > 1000 {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Diese Serie enthält zu viel Inhalt. Bitte einen kürzeren Zeitraum wählen.",
                ));
            }
        }
    }
    Err(ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Diese Serie ist für den gewählten Zeitraum zu aufwändig.",
    ))
}

pub(crate) fn remap(spec: &Value, exceptions: &Value) -> Result<Value, ApiError> {
    let exceptions = exceptions.as_object().ok_or_else(invalid)?;
    if exceptions.is_empty() {
        return Ok(json!({}));
    }
    let mut wanted = std::collections::HashMap::new();
    for change in exceptions.values() {
        let sequence = change["sequence"]
            .as_i64()
            .filter(|n| (1..=100000).contains(n))
            .ok_or_else(invalid)?;
        if wanted.insert(sequence, change).is_some() {
            return Err(invalid());
        }
    }
    let (original, time) = parsed(&spec["start"])?;
    let zone = TimeZone::get(spec["timezone"].as_str().unwrap_or("UTC")).map_err(|_| invalid())?;
    let start = time.map_or(original.date(), |(ts, _)| zone.to_datetime(ts).date());
    let requested = wanted.keys().copied().collect();
    let values = expand(
        spec,
        start,
        Date::new(9998, 12, 31).map_err(|_| range_error())?,
        &zone,
        Some(&requested),
        None,
    )?;
    let mut mapped = serde_json::Map::new();
    for value in values {
        if let Some(change) = value["series_sequence"]
            .as_i64()
            .and_then(|n| wanted.get(&n))
        {
            mapped.insert(
                value["occurrence_key"]
                    .as_str()
                    .ok_or_else(invalid)?
                    .to_owned(),
                (*change).clone(),
            );
        }
    }
    if mapped.len() != wanted.len() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Spätere Ausnahmen passen nicht vollständig in die neue Serie. Es wurde nichts geändert.",
        ));
    }
    Ok(mapped.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn weekly(recurrence: Value, cancelled: &[&str]) -> Value {
        let exceptions: serde_json::Map<_, _> = cancelled
            .iter()
            .map(|key| ((*key).to_owned(), json!({"cancelled": true})))
            .collect();
        json!({"start":"2027-03-22T09:00:00+01:00","end":"2027-03-22T09:30:00+01:00","timezone":"Europe/Berlin",
            "repeat":"weekly","recurrence":recurrence,"_exceptions":exceptions})
    }

    fn after(spec: &Value, from: &str) -> Option<String> {
        next(spec, from.parse().unwrap())
            .map_err(|refused| refused.1)
            .unwrap()
            .map(|time| time["start"].as_str().unwrap().to_owned())
    }

    #[test]
    fn the_next_time_keeps_its_hour_and_skips_what_is_cancelled() {
        let spec = weekly(json!({"interval":1}), &[]);
        let at = |text: &str| Some(text.to_owned());
        // At its own instant it is itself; a second later the one after, at nine across the change of the clock.
        assert_eq!(
            after(&spec, "2027-03-22T08:00:00Z"),
            at("2027-03-22T09:00:00+01:00")
        );
        assert_eq!(
            after(&spec, "2027-03-22T08:00:01Z"),
            at("2027-03-29T09:00:00+02:00")
        );
        // Years later, past the span a calendar page asks for.
        assert_eq!(
            after(&spec, "2031-01-01T00:00:00Z"),
            at("2031-01-06T09:00:00+01:00")
        );
        let spec = weekly(json!({"interval":2}), &["2027-04-05T07:00:00+00:00"]);
        assert_eq!(
            after(&spec, "2027-03-22T08:00:01Z"),
            at("2027-04-19T09:00:00+02:00")
        );
    }

    #[test]
    fn a_rule_that_has_run_out_has_no_next_time() {
        let twice = weekly(json!({"interval":1,"count":2}), &[]);
        assert!(after(&twice, "2027-03-23T00:00:00Z").is_some());
        assert_eq!(after(&twice, "2027-03-29T07:00:01Z"), None);
        let until = weekly(
            json!({"interval":1,"until":"2027-03-29"}),
            &["2027-03-29T07:00:00+00:00"],
        );
        assert_eq!(after(&until, "2027-03-22T08:00:01Z"), None);
    }
    #[test]
    fn moved_times_replace_their_original_day_and_sort_by_actual_start() {
        let mut spec = weekly(json!({"interval":1,"count":2}), &[]);
        let key = "2027-03-22T08:00:00+00:00";
        let mut check = |start: &str, from: &str, expected: &str| {
            spec["_exceptions"][key] = json!({"sequence":1,"event":{"start":start}});
            assert_eq!(after(&spec, from).as_deref(), Some(expected));
        };
        check(
            "2027-03-20T09:00:00+01:00",
            "2027-03-19T08:00:00Z",
            "2027-03-20T09:00:00+01:00",
        );
        check(
            "2027-03-20T09:00:00+01:00",
            "2027-03-21T08:00:00Z",
            "2027-03-29T09:00:00+02:00",
        );
        check(
            "2027-03-30T09:00:00+02:00",
            "2027-03-19T08:00:00Z",
            "2027-03-29T09:00:00+02:00",
        );
        check(
            "2027-03-30T09:00:00+02:00",
            "2027-03-29T08:00:00Z",
            "2027-03-30T09:00:00+02:00",
        );
    }
}
