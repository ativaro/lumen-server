//! The installer and the updater must agree on the exact bytes Compose hands to both processes.
pub const INSTALL_FILE_LIMIT: u64 = 16384;

pub fn valid(value: &str) -> bool {
    value.chars().count() >= 32
}

/// The cluster API and updater share a dedicated word. An explicit Secret takes precedence.
pub fn updater_token() -> Option<String> {
    use ring::hmac;

    if let Some(word) = std::env::var_os("LUMEN_UPDATER_TOKEN") {
        let word = word.to_str()?.trim();
        return (!word.is_empty()).then(|| word.to_owned());
    }
    let secret = std::env::var("LUMEN_SECRET_KEY").ok()?;
    if !valid(&secret) {
        return None;
    }
    let key = hmac::Key::new(hmac::HMAC_SHA256, secret.as_bytes());
    Some(
        hmac::sign(&key, b"lumen-updater/v1")
            .as_ref()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect(),
    )
}

// Compose interpolates even double-quoted values. It understands escaped quotes,
// backslashes and line endings, but not JSON's Unicode escapes for other controls.
pub fn assignment(key: &str) -> Option<String> {
    if !valid(key) || key.contains('\0') {
        return None;
    }
    let quoted = key
        .replace('\\', "\\\\")
        .replace('"', "\\\"")
        .replace('$', "$$")
        .replace('\r', "\\r")
        .replace('\n', "\\n");
    Some(format!("LUMEN_SECRET_KEY=\"{quoted}\""))
}

/// The variable a line of `.env` sets, read as Compose reads it (`export NAME=…`, `NAME : …`); a bare name sets none.
pub fn env_name(line: &str) -> &str {
    let line = line.trim_start();
    let line = line
        .strip_prefix("export")
        .filter(|rest| rest.starts_with(char::is_whitespace))
        .map_or(line, str::trim_start);
    line.split_once(['=', ':'])
        .map_or("", |(name, _)| name.trim_end())
}
