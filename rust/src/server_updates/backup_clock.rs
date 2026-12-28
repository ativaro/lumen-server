//! Identify a night by civil date. Jiff's compatible mapping uses the first
//! occurrence of a repeated time and shifts a nonexistent time past the gap.
use jiff::{
    Span, Timestamp,
    civil::{Date, Time},
    tz::TimeZone,
};
pub fn night(zone: &str, hour: i8, now: Timestamp) -> Result<(Date, i64), jiff::Error> {
    let zone = TimeZone::get(zone)?;
    let today = zone.to_datetime(now).date();
    let time = Time::new(hour, 0, 0, 0)?;
    let at = |day: Date| {
        zone.to_ambiguous_timestamp(day.to_datetime(time))
            .compatible()
    };
    let start = at(today)?;
    if start > now {
        Ok((today.checked_sub(Span::new().days(1))?, start.as_second()))
    } else {
        Ok((
            today,
            at(today.checked_add(Span::new().days(1))?)?.as_second(),
        ))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn skipped_hour_catches_up_and_repeated_hour_is_one_night() {
        let at = |when: &str| night("Europe/Zurich", 2, when.parse().unwrap()).unwrap();
        let (day, next) = at("2026-03-29T00:59:00Z");
        assert_eq!(day.to_string(), "2026-03-28");
        assert_eq!(
            next,
            "2026-03-29T01:00:00Z"
                .parse::<Timestamp>()
                .unwrap()
                .as_second()
        );
        assert_eq!(at("2026-03-29T01:00:00Z").0.to_string(), "2026-03-29");
        assert_eq!(at("2026-10-25T00:05:00Z"), at("2026-10-25T01:01:00Z"));
        assert!(night("bad/zone", 3, Timestamp::UNIX_EPOCH).is_err());
    }
}
