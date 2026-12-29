//! Embedded VTIMEZONE rules, evaluated as local wall times before applying TZOFFSETFROM.
use crate::{
    api::ApiError,
    calendar_ical::{invalid, property},
};
use icalendar::parser::Component;
use jiff::{
    civil::DateTime,
    tz::{Offset, TimeZone},
};
use rrule::RRuleSet;
use std::collections::{BTreeMap, HashMap, HashSet};

fn offset(raw: &str) -> Result<i32, ApiError> {
    if !matches!(raw.len(), 5 | 7)
        || !matches!(raw.as_bytes()[0], b'+' | b'-')
        || !raw[1..].bytes().all(|c| c.is_ascii_digit())
    {
        return Err(invalid());
    }
    let hour = raw[1..3].parse::<i32>().map_err(|_| invalid())?;
    let minute = raw[3..5].parse::<i32>().map_err(|_| invalid())?;
    let second = if raw.len() == 7 {
        raw[5..7].parse::<i32>().map_err(|_| invalid())?
    } else {
        0
    };
    if hour > 23 || minute > 59 || second > 59 {
        return Err(invalid());
    }
    Ok((hour * 3600 + minute * 60 + second) * if raw.starts_with('-') { -1 } else { 1 })
}
fn wall(raw: &str) -> Result<i64, ApiError> {
    if raw.len() != 15 || !raw.is_ascii() || raw.as_bytes()[8] != b'T' {
        return Err(invalid());
    }
    let value: DateTime = format!(
        "{}-{}-{}T{}:{}:{}",
        &raw[..4],
        &raw[4..6],
        &raw[6..8],
        &raw[9..11],
        &raw[11..13],
        &raw[13..15]
    )
    .parse()
    .map_err(|_| invalid())?;
    if value.year() < 1 {
        return Err(invalid());
    }
    Offset::UTC
        .to_timestamp(value)
        .map(|t| t.as_second())
        .map_err(|_| invalid())
}
fn header(out: &mut Vec<u8>, count: usize, types: usize) {
    out.extend_from_slice(b"TZif2");
    out.extend_from_slice(&[0; 15]);
    for n in [0, 0, 0, count, types, 8] {
        out.extend_from_slice(&(n as u32).to_be_bytes());
    }
}
fn info(out: &mut Vec<u8>, (offset, dst): (i32, bool)) {
    out.extend_from_slice(&offset.to_be_bytes());
    out.extend_from_slice(&[u8::from(dst), if dst { 4 } else { 0 }]);
}
fn zone(
    component: &Component<'_>,
    id: &str,
    horizon: i16,
    budget: &mut usize,
) -> Result<TimeZone, ApiError> {
    if component.components.is_empty() || component.components.len() > 32 {
        return Err(invalid());
    }
    let bound: RRuleSet = format!("DTSTART:{horizon:04}1231T235959Z\nRRULE:FREQ=YEARLY;COUNT=1")
        .parse()
        .map_err(|_| invalid())?;
    let mut transitions = BTreeMap::new();
    for part in &component.components {
        let dst = part.name.as_str().eq_ignore_ascii_case("DAYLIGHT");
        if !dst && !part.name.as_str().eq_ignore_ascii_case("STANDARD") {
            return Err(invalid());
        }
        let field = |key| {
            property(part, key)?
                .map(|p| p.val.as_str())
                .ok_or_else(invalid)
        };
        let from = offset(field("TZOFFSETFROM")?)?;
        let to = offset(field("TZOFFSETTO")?)?;
        let start = field("DTSTART")?;
        let rule = property(part, "RRULE")?;
        // With a rule its instances are the changes. Exchange anchors both rules in 1601 on a day neither of them
        // hits, at times that are the same instant: taken as changes they would contradict each other.
        let mut dates = vec![];
        let first = wall(start)?;
        if rule.is_none() {
            dates.push(first);
        }
        if let Some(rule) = rule {
            let mut until = None;
            let mut pieces = vec![];
            let mut keys = HashSet::new();
            for piece in rule.val.as_str().split(';') {
                let (key, value) = piece.split_once('=').ok_or_else(invalid)?;
                if !keys.insert(key.to_ascii_uppercase()) || piece.chars().any(char::is_control) {
                    return Err(invalid());
                }
                if key.eq_ignore_ascii_case("UNTIL") {
                    until = Some(wall(value.strip_suffix('Z').ok_or_else(invalid)?)?);
                    continue;
                }
                pieces.push(piece);
            }
            if until.is_some() && keys.contains("COUNT") {
                return Err(invalid());
            }
            let set: RRuleSet = format!("DTSTART:{start}Z\nRRULE:{}", pieces.join(";"))
                .parse()
                .map_err(|_| invalid())?;
            let results = set.before(*bound.get_dt_start()).all(16001);
            if results.limited {
                return Err(invalid());
            }
            dates.extend(
                results
                    .dates
                    .iter()
                    .map(|d| d.timestamp())
                    .filter(|t| until.is_none_or(|end| t - i64::from(from) <= end)),
            );
        }
        for rdate in part
            .properties
            .iter()
            .filter(|p| p.name.as_str().eq_ignore_ascii_case("RDATE"))
        {
            for value in rdate.val.as_str().split(',') {
                dates.push(wall(value)?);
            }
        }
        *budget = budget.checked_sub(dates.len()).ok_or_else(invalid)?;
        for date in dates {
            // Two rules that agree on the offsets say the same: Exchange writes a zone without summer time as
            // STANDARD and as DAYLIGHT.
            if transitions
                .insert(date - i64::from(from), (from, to, dst))
                .is_some_and(|old| (old.0, old.1) != (from, to))
            {
                return Err(invalid());
            }
        }
    }
    let initial = (
        transitions.first_key_value().ok_or_else(invalid)?.1.0,
        false,
    );
    let mut types = vec![initial];
    let mut indices = vec![];
    for &(_, to, dst) in transitions.values() {
        let item = (to, dst);
        let index = if let Some(n) = types.iter().position(|v| *v == item) {
            n
        } else {
            types.push(item);
            types.len() - 1
        };
        indices.push(u8::try_from(index).map_err(|_| invalid())?);
    }
    let mut bytes = vec![];
    header(&mut bytes, 0, 1);
    info(&mut bytes, initial);
    bytes.extend_from_slice(b"STD\0DST\0");
    header(&mut bytes, transitions.len(), types.len());
    for time in transitions.keys() {
        bytes.extend_from_slice(&time.to_be_bytes());
    }
    bytes.extend(indices);
    for item in types {
        info(&mut bytes, item);
    }
    bytes.extend_from_slice(b"STD\0DST\0\n\n");
    TimeZone::tzif(id, &bytes).map_err(|_| invalid())
}
pub fn embedded(
    calendar: &Component<'_>,
    horizon: i16,
) -> Result<HashMap<String, TimeZone>, ApiError> {
    let mut zones = HashMap::new();
    let mut budget = 50000usize;
    for component in calendar
        .components
        .iter()
        .filter(|c| c.name.as_str().eq_ignore_ascii_case("VTIMEZONE"))
    {
        let id = property(component, "TZID")?
            .map(|p| p.val.as_str())
            .filter(|v| !v.is_empty() && v.len() <= 500 && !v.chars().any(char::is_control))
            .ok_or_else(invalid)?;
        if zones.len() >= 16 || zones.contains_key(id) {
            return Err(invalid());
        }
        zones.insert(id.to_owned(), zone(component, id, horizon, &mut budget)?);
    }
    Ok(zones)
}
