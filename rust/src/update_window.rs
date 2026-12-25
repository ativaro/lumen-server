//! Both managers persist this same one-shot decision before acknowledging it.
//! Times are UTC epoch seconds. An empty start means "from receipt", never tomorrow.
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Window {
    pub id: String,
    pub offer: String,
    pub start: i64,
    pub end: i64,
}

impl Window {
    pub fn new(
        id: String,
        offer: String,
        start: Option<i64>,
        now: i64,
        expires: i64,
    ) -> Option<Self> {
        let start = start.unwrap_or(now);
        let end = start.checked_add(3600)?;
        (start >= now && start <= now + 86400 && end <= expires).then_some(Self {
            id,
            offer,
            start,
            end,
        })
    }

    pub fn open(&self, now: i64) -> bool {
        self.start <= now && now < self.end
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_window_has_one_start_and_no_next_day_retry() {
        let plan = |start| Window::new("id".into(), "pin".into(), start, 1000, 5000);
        let w = plan(Some(1400)).unwrap();
        assert!(!w.open(1399));
        assert!(w.open(1400) && w.open(4999));
        assert!(!w.open(5000) && !w.open(87800));
        assert!(plan(Some(999)).is_none() && plan(Some(1401)).is_none());
        assert!(plan(Some(i64::MAX)).is_none());
        assert_eq!(plan(None).unwrap().end, 4600);
    }
}
