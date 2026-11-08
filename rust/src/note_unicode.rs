//! Match the current Unicode 16 Notes identities independently of Rust's Unicode version.
use caseless::Caseless;
use unicode_normalization::UnicodeNormalization;
#[path = "note_unicode_data.rs"]
mod data;

fn contains(table: &[(u32, u32)], ch: char) -> bool {
    let n = u32::from(ch);
    table
        .get(table.partition_point(|(_, end)| *end < n))
        .is_some_and(|(start, _)| *start <= n)
}
pub(crate) fn word(ch: char) -> bool {
    contains(data::WORD, ch)
}
pub(crate) fn digit(ch: char) -> bool {
    contains(data::DIGIT, ch)
}
pub(crate) fn whitespace(ch: char) -> bool {
    ch.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&ch)
}
pub(crate) fn printable(ch: char) -> bool {
    !contains(data::NON_PRINTABLE, ch)
}
pub(crate) fn tag_fold(value: &str) -> String {
    value.nfc().default_case_fold().collect()
}

pub(crate) fn wide(ch: char) -> bool {
    contains(data::WIDE, ch)
}
pub(crate) fn search_fold(value: &str) -> String {
    value.nfkc().default_case_fold().collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    #[test]
    fn printable_names_match_all_python_unicode_scalars() {
        let mut digest = Sha256::new();
        for ch in (0..=0x10ffff).filter_map(char::from_u32) {
            digest.update([u8::from(printable(ch))]);
        }
        let actual: String = digest
            .finalize()
            .iter()
            .map(|value| format!("{value:02x}"))
            .collect();
        assert_eq!(actual, data::PRINTABLE_DIGEST);
    }

    #[test]
    fn all_unicode_scalars_match_independent_python_reference() {
        assert_eq!(caseless::UNICODE_VERSION, (16, 0, 0));
        assert_eq!(unicode_normalization::UNICODE_VERSION, (16, 0, 0));
        let mut digest = Sha256::new();
        for ch in (0..=0x10ffff).filter_map(char::from_u32) {
            digest.update([u8::from(word(ch)), u8::from(digit(ch))]);
            let value = ch.to_string();
            for text in [
                caseless::default_case_fold_str(&value),
                value.nfc().collect::<String>(),
            ] {
                digest.update(u16::try_from(text.len()).unwrap().to_le_bytes());
                digest.update(text.as_bytes());
            }
        }
        let actual: String = digest
            .finalize()
            .iter()
            .map(|v| format!("{v:02x}"))
            .collect();
        assert_eq!(actual, data::SCALAR_DIGEST);
    }
}
