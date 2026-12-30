//! Bounded header decoding; raw messages and addresses are never logged.
use crate::api::ApiError;
use axum::http::StatusCode;
use mail_parser::{HeaderForm, MessageParser};
use serde_json::{Value, json};

const FIELDS: [(&str, &str); 10] = [
    ("subject", "Subject"),
    ("sender", "From"),
    ("sent", "Date"),
    ("to", "To"),
    ("cc", "Cc"),
    ("reply_to", "Reply-To"),
    ("message_id", "Message-ID"),
    ("in_reply_to", "In-Reply-To"),
    ("references", "References"),
    // Says that no person sent it (`taskexec_inbox::answered`); not stored.
    ("auto_submitted", "Auto-Submitted"),
];

pub(crate) fn parse(raw: &[u8]) -> Result<Value, ApiError> {
    if raw.len() > 12000 {
        return Err(ApiError(
            StatusCode::BAD_GATEWAY,
            "Die Nachrichtenköpfe überschreiten das Lesebudget.",
        ));
    }
    let parser = FIELDS
        .iter()
        .fold(MessageParser::new(), |parser, (_, name)| {
            parser.header(*name, HeaderForm::Text)
        });
    let message = parser.parse_headers(raw);
    Ok(FIELDS
        .iter()
        .map(|(key, name)| {
            let header = message
                .as_ref()
                .and_then(|message| message.headers().all(*name).next());
            let value = header
                .and_then(|header| header.value().as_text())
                .unwrap_or_default();
            let rendered = if matches!(*name, "From" | "To" | "Cc" | "Reply-To") {
                header.and_then(addresses)
            } else {
                None
            };
            (
                (*key).to_owned(),
                json!(
                    rendered
                        .unwrap_or_else(|| display(name, value))
                        .chars()
                        .take(1000)
                        .collect::<String>()
                ),
            )
        })
        .collect())
}

fn phrase(value: &str) -> String {
    if value.chars().any(|c| "()<>@,:;.\\\"[]".contains(c)) {
        format!("\"{}\"", value.replace('\\', "\\\\").replace('\"', "\\\""))
    } else {
        value.to_owned()
    }
}
fn mailbox(value: mail_parser::Mailbox<'_>) -> Option<String> {
    let address = value.address()?;
    Some(match value.name().filter(|s| !s.is_empty()) {
        Some(name) => format!("{} <{}>", phrase(name), address),
        None => address.to_owned(),
    })
}
fn addresses(header: mail_parser::Header<'_>) -> Option<String> {
    let parsed = header.parse_as(HeaderForm::Addresses);
    let addresses = parsed.value().as_address()?;
    addresses
        .iter()
        .map(|address| match address {
            mail_parser::Address::Mailbox(value) => mailbox(value),
            mail_parser::Address::Group(group) => {
                let name = group.name()?;
                let members = group
                    .mailboxes()
                    .map(mailbox)
                    .collect::<Option<Vec<_>>>()?
                    .join(", ");
                Some(format!(
                    "{}:{};",
                    phrase(name),
                    if members.is_empty() {
                        members
                    } else {
                        format!(" {members}")
                    }
                ))
            }
        })
        .collect::<Option<Vec<_>>>()
        .map(|items| items.join(", "))
}

fn display(name: &str, value: &str) -> String {
    if name == "Date"
        && let Some(date) = mail_parser::DateTime::parse_rfc822(value)
        && (1..=9999).contains(&date.year)
        && date.tz_hour < 24
        && date.tz_minute < 60
        && jiff::civil::DateTime::new(
            date.year as i16,
            date.month as i8,
            date.day as i8,
            date.hour as i8,
            date.minute as i8,
            date.second as i8,
            0,
        )
        .is_ok()
    {
        return format!(
            "{}, {:02} {} {:04} {:02}:{:02}:{:02} {}{:02}{:02}",
            mail_parser::DOW[date.day_of_week() as usize],
            date.day,
            mail_parser::MONTH[date.month as usize - 1],
            date.year,
            date.hour,
            date.minute,
            date.second,
            if date.tz_before_gmt { "-" } else { "+" },
            date.tz_hour,
            date.tz_minute
        );
    }
    value.to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn encoded_headers_keep_first_field_and_bounded_unicode() {
        let value=parse(b"Subject: =?utf-8?q?Gr=C3=BCsse?=\r\nSubject: ignored\r\nFrom: =?utf-8?q?J=C3=B6rg?= <sender@example.test>\r\nReferences: <one>\r\n <two>\r\nAuto-submitted: auto-replied\r\n\r\n").unwrap_or_else(|_|panic!("headers"));
        assert_eq!(value["subject"], "Grüsse");
        assert_eq!(value["sender"], "Jörg <sender@example.test>");
        assert_eq!(value["references"], "<one> <two>");
        assert_eq!(value["auto_submitted"], "auto-replied");
        assert!(parse(&vec![b'x'; 12001]).is_err());
        assert_eq!(
            display("Date", "Mon, 6 Nov 2026 09:30:00 GMT"),
            "Fri, 06 Nov 2026 09:30:00 +0000"
        );
        assert_eq!(
            display("Date", "Fri, 6 Nov 2026 09:30:00 -0000"),
            "Fri, 06 Nov 2026 09:30:00 -0000"
        );
        assert_eq!(display("Date", "not a date"), "not a date");
    }
}
