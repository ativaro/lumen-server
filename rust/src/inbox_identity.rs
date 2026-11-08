//! Provider identities are accepted only after the RS256 signature and OIDC claims match.
use crate::api::{ApiError, invalid};
use base64::Engine;
use serde_json::Value;
use subtle::ConstantTimeEq;

pub(crate) fn address(raw: &str) -> Result<&str, ApiError> {
    if raw.len() > 254
        || raw
            .bytes()
            .any(|b| !(33..127).contains(&b) || b"<>(),;:\"\\".contains(&b))
    {
        return Err(invalid());
    }
    let mut parts = raw.split('@');
    let local = parts.next().unwrap_or_default();
    let domain = parts.next().unwrap_or_default();
    if local.is_empty()
        || parts.next().is_some()
        || !domain
            .split_once('.')
            .is_some_and(|(a, b)| !a.is_empty() && !b.is_empty())
    {
        return Err(invalid());
    }
    Ok(raw)
}
fn decode(raw: &str) -> Result<Vec<u8>, ApiError> {
    use base64::engine::{DecodePaddingMode, GeneralPurpose, GeneralPurposeConfig};
    GeneralPurpose::new(
        &base64::alphabet::URL_SAFE,
        GeneralPurposeConfig::new().with_decode_padding_mode(DecodePaddingMode::Indifferent),
    )
    .decode(raw)
    .map_err(|_| invalid())
}
fn text<'a>(claims: &'a Value, key: &str) -> Result<&'a str, ApiError> {
    claims[key].as_str().ok_or_else(invalid)
}
pub(crate) fn verify(
    provider: &str,
    token: &str,
    keys: &Value,
    client: &str,
    tenant: &str,
    nonce: &str,
    now: i64,
) -> Result<(String, String), ApiError> {
    if token.len() > 32768 {
        return Err(invalid());
    }
    let pieces = token.split('.').collect::<Vec<_>>();
    if pieces.len() != 3 {
        return Err(invalid());
    }
    let header = crate::mcp_frames::json(&decode(pieces[0])?).map_err(|_| invalid())?;
    if header["alg"] != "RS256" || header.get("crit").is_some() {
        return Err(invalid());
    }
    let kid = text(&header, "kid")?;
    if kid.is_empty() || kid.len() > 500 {
        return Err(invalid());
    }
    let keys = keys["keys"]
        .as_array()
        .filter(|keys| keys.len() <= 100)
        .ok_or_else(invalid)?;
    let matching = keys
        .iter()
        .filter(|key| key["kid"] == kid && key["kty"] == "RSA")
        .collect::<Vec<_>>();
    if matching.len() != 1 {
        return Err(invalid());
    }
    let key = matching[0];
    let modulus = decode(text(key, "n")?)?;
    let exponent = decode(text(key, "e")?)?;
    let signed = format!("{}.{}", pieces[0], pieces[1]);
    ring::signature::RsaPublicKeyComponents {
        n: modulus.as_slice(),
        e: exponent.as_slice(),
    }
    .verify(
        &ring::signature::RSA_PKCS1_2048_8192_SHA256,
        signed.as_bytes(),
        &decode(pieces[2])?,
    )
    .map_err(|_| invalid())?;
    let claims = crate::mcp_frames::json(&decode(pieces[1])?).map_err(|_| invalid())?;
    if claims["exp"].as_i64().is_none_or(|v| v <= now)
        || claims["iat"].as_i64().is_none_or(|v| v > now)
        || claims
            .get("nbf")
            .is_some_and(|v| v.as_i64().is_none_or(|v| v > now))
        || !match &claims["aud"] {
            Value::String(v) => v == client,
            Value::Array(v) => v.iter().any(|v| v == client),
            _ => false,
        }
        || claims.get("azp").is_some_and(|v| v != client)
        || !bool::from(text(&claims, "nonce")?.as_bytes().ct_eq(nonce.as_bytes()))
    {
        return Err(invalid());
    }
    let subject = text(&claims, "sub")?;
    if subject.is_empty() || subject.chars().count() > 500 {
        return Err(invalid());
    }
    let (mail, subject) = match provider {
        "google" => {
            if !matches!(
                text(&claims, "iss")?,
                "accounts.google.com" | "https://accounts.google.com"
            ) || claims["email_verified"] != true
            {
                return Err(invalid());
            }
            (text(&claims, "email")?, subject.to_owned())
        }
        "microsoft" => {
            let tid = text(&claims, "tid")?
                .parse::<uuid::Uuid>()
                .map_err(|_| invalid())?
                .to_string();
            if claims["iss"] != format!("https://login.microsoftonline.com/{tid}/v2.0")
                || (!matches!(tenant, "common" | "consumers" | "organizations") && tenant != tid)
                || (tenant == "consumers" && tid != "9188040d-6c67-4c5b-b112-36a304b66dad")
                || (tenant == "organizations" && tid == "9188040d-6c67-4c5b-b112-36a304b66dad")
            {
                return Err(invalid());
            }
            (
                claims["preferred_username"]
                    .as_str()
                    .filter(|v| !v.is_empty())
                    .or_else(|| claims["email"].as_str())
                    .ok_or_else(invalid)?,
                format!("{tid}:{subject}"),
            )
        }
        _ => return Err(invalid()),
    };
    if subject.chars().count() > 500 {
        return Err(invalid());
    }
    Ok((address(mail)?.to_ascii_lowercase(), subject))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    #[ignore = "Signed provider identities supplied by the isolated Python fixture"]
    fn signed_provider_identities() {
        let path = std::env::var("LUMEN_RUST_TEST_FIXTURE").expect("isolated fixture required");
        let fixture: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
        let cases = fixture.as_array().unwrap();
        assert!(cases.len() >= 10);
        for row in cases {
            let result = verify(
                row["provider"].as_str().unwrap(),
                row["token"].as_str().unwrap(),
                &row["keys"],
                "synthetic-client",
                row["tenant"].as_str().unwrap(),
                "synthetic-nonce",
                2000,
            );
            assert!(
                result.is_ok() == row["valid"].as_bool().unwrap(),
                "identity validation mismatch"
            );
            if let Ok((address, subject)) = result {
                assert!(address == "alex@example.test" && !subject.is_empty());
            }
        }
    }
}
