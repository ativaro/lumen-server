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

/// Why an update did not happen, as one sentence for the updates page. Lumen or its release tool wrote it, never
/// another program's output. The page can be older than the sentence (after a way back), so both languages travel.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct Reason {
    pub de: String,
    /// Empty for a sentence of the running program, whose English its page has in its catalogue.
    #[serde(default)]
    pub en: String,
    /// Said before a switch: the booking stays and is tried again.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub wait: bool,
}

impl Reason {
    /// A program says its reason in a line of its own that starts like this.
    pub const MARK: &str = "Lumen-Update-Reason: ";

    pub fn new(de: &str, en: &str) -> Self {
        Self {
            de: de.into(),
            en: en.into(),
            wait: false,
        }
    }

    /// The booked time ran out while work was still running.
    pub fn busy() -> Self {
        Self::new(
            "Bis zum Ende der gewählten Zeit liefen noch Aufträge.",
            "Tasks were still running until the chosen time ended.",
        )
    }

    /// What arrives from outside this program: a short plain sentence in both languages, or nothing.
    pub fn parse(json: &str) -> Option<Self> {
        serde_json::from_str::<Self>(json).ok()?.accept()
    }

    pub fn accept(self) -> Option<Self> {
        [&self.de, &self.en]
            .iter()
            .all(|t| !t.trim().is_empty() && t.len() <= 400 && !t.chars().any(char::is_control))
            .then_some(self)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_reason_from_outside_is_a_short_plain_sentence_in_both_languages() {
        let said =
            Reason::parse(r#"{"de":"Zu wenig Platz.","en":"Not enough room.","more":1}"#).unwrap();
        assert!(said.de == "Zu wenig Platz." && !said.wait);
        for refused in [
            r#"{"de":"Nur deutsch."}"#.to_owned(),
            r#"{"de":"a","en":" "}"#.to_owned(),
            r#"{"de":"zwei\nZeilen","en":"two"}"#.to_owned(),
            format!(r#"{{"de":"{}","en":"long"}}"#, "x".repeat(401)),
            "docker: permission denied".to_owned(),
        ] {
            assert_eq!(Reason::parse(&refused), None, "{refused}");
        }
    }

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
