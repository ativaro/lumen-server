//! Pure OAuth metadata rules shared by discovery and callback validation (RFC 9728/9207).
use crate::{api::ApiError, mcp_oauth_tokens::denied, service_config};
use axum::http::HeaderMap;
use serde_json::Value;
use std::collections::BTreeMap;

pub(crate) fn origin(value: &str) -> Result<String, ApiError> {
    let offset = value.find("://").ok_or_else(denied)? + 3;
    let end = value[offset..]
        .find(['/', '?', '#'])
        .map_or(value.len(), |v| offset + v);
    let origin = value[..end].to_owned();
    service_config::url(value, &origin, false)?;
    Ok(origin)
}
pub(crate) fn discovery(
    server: &str,
    advertised: Option<&str>,
    authorization: bool,
) -> Result<Vec<String>, ApiError> {
    let target = advertised.unwrap_or(server);
    let origin = origin(target)?;
    let url = reqwest::Url::parse(target).map_err(|_| denied())?;
    let mut values = Vec::new();
    if !authorization {
        if let Some(url) = advertised {
            self::origin(url)?;
            values.push(url.to_owned());
        }
        let original = reqwest::Url::parse(server).map_err(|_| denied())?;
        let base = self::origin(server)?;
        if original.path() != "/" {
            values.push(format!(
                "{base}/.well-known/oauth-protected-resource{}",
                original.path()
            ));
        }
        values.push(format!("{base}/.well-known/oauth-protected-resource"));
    } else if advertised.is_none() {
        values.push(format!("{origin}/.well-known/oauth-authorization-server"));
    } else if url.path() != "/" {
        let path = url.path().trim_end_matches('/');
        values.extend([
            format!("{origin}/.well-known/oauth-authorization-server{path}"),
            format!("{origin}/.well-known/openid-configuration{path}"),
            format!("{origin}{path}/.well-known/openid-configuration"),
        ]);
    } else {
        values.extend([
            format!("{origin}/.well-known/oauth-authorization-server"),
            format!("{origin}/.well-known/openid-configuration"),
        ]);
    }
    values.dedup();
    Ok(values)
}

pub(crate) fn challenge(headers: &HeaderMap) -> Result<BTreeMap<String, String>, ApiError> {
    let mut result = BTreeMap::new();
    for header in headers.get_all("www-authenticate") {
        let raw = header.to_str().map_err(|_| denied())?;
        if raw.len() > 16000 {
            return Err(denied());
        }
        let mut part = String::new();
        let mut quoted = false;
        let mut escape = false;
        let mut parts = Vec::new();
        for c in raw.chars() {
            if escape {
                part.push(c);
                escape = false;
                continue;
            }
            if c == '\\' && quoted {
                escape = true;
                part.push(c);
                continue;
            }
            if c == '"' {
                quoted = !quoted;
                part.push(c);
            } else if c == ',' && !quoted {
                parts.push(std::mem::take(&mut part));
            } else {
                part.push(c);
            }
        }
        if quoted || escape {
            return Err(denied());
        }
        parts.push(part);
        let mut bearer = false;
        for part in parts {
            let mut part = part.trim();
            if part.eq_ignore_ascii_case("bearer") {
                bearer = true;
                continue;
            }
            if let Some((scheme, rest)) = part.split_once([' ', '\t'])
                && !scheme.contains('=')
                && !rest.trim_start().starts_with('=')
            {
                bearer = scheme.eq_ignore_ascii_case("bearer");
                part = rest.trim();
            }
            if !bearer {
                continue;
            }
            let (key, value) = part.split_once('=').ok_or_else(denied)?;
            let key = key.trim();
            let value = value.trim();
            if !["resource_metadata", "scope", "error"].contains(&key) {
                continue;
            }
            let value = if value.starts_with('"') {
                serde_json::from_str::<String>(value).map_err(|_| denied())?
            } else {
                value.to_owned()
            };
            if !crate::mcp_frames::text(&value, 8000)
                || result.insert(key.to_owned(), value).is_some()
            {
                return Err(denied());
            }
        }
    }
    Ok(result)
}

pub(crate) fn resource(server: &str, metadata: &Value) -> Result<String, ApiError> {
    let mut target = reqwest::Url::parse(server).map_err(|_| denied())?;
    target.set_query(None);
    target.set_fragment(None);
    let default = target.to_string().trim_end_matches('/').to_owned();
    let Some(value) = metadata.get("resource") else {
        return Ok(default);
    };
    let value = value.as_str().ok_or_else(denied)?;
    origin(value)?;
    let selected = reqwest::Url::parse(value).map_err(|_| denied())?;
    let path = selected.path().trim_end_matches('/');
    if selected.origin() != target.origin()
        || selected.query().is_some()
        || selected.fragment().is_some()
        || !(target.path() == path
            || target
                .path()
                .strip_prefix(path)
                .is_some_and(|tail| tail.starts_with('/')))
    {
        return Err(denied());
    }
    Ok(value.trim_end_matches('/').to_owned())
}
pub(crate) fn issuer(metadata: &Value, expected: &str) -> Result<String, ApiError> {
    let issuer = metadata["issuer"].as_str().ok_or_else(denied)?;
    origin(issuer)?;
    if reqwest::Url::parse(issuer)
        .map_err(|_| denied())?
        .query()
        .is_some()
        || reqwest::Url::parse(expected)
            .map_err(|_| denied())?
            .query()
            .is_some()
    {
        return Err(denied());
    }
    // An address without a path is the same with and without its closing slash (RFC 3986 6.2.3);
    // services name their sign-in either way.
    if issuer != expected
        && !(issuer.trim_end_matches('/') == expected.trim_end_matches('/')
            && reqwest::Url::parse(issuer).map_err(|_| denied())?.path() == "/")
    {
        return Err(denied());
    }
    for key in ["authorization_endpoint", "token_endpoint"] {
        origin(metadata[key].as_str().ok_or_else(denied)?)?;
    }
    if metadata["response_types_supported"]
        .as_array()
        .is_none_or(|v| !v.contains(&Value::String("code".into())))
    {
        return Err(denied());
    }
    Ok(issuer.to_owned())
}
pub(crate) fn scopes(
    challenge: Option<&str>,
    resource: &Value,
    metadata: &Value,
) -> Result<Option<String>, ApiError> {
    let mut selected = if let Some(value) = challenge {
        Some(value.to_owned())
    } else {
        let array = resource
            .get("scopes_supported")
            .filter(|v| !v.is_null())
            .or_else(|| metadata.get("scopes_supported"));
        match array {
            None | Some(Value::Null) => None,
            Some(value) => Some(
                value
                    .as_array()
                    .ok_or_else(denied)?
                    .iter()
                    .map(|v| v.as_str().ok_or_else(denied))
                    .collect::<Result<Vec<_>, _>>()?
                    .join(" "),
            ),
        }
    };
    if let Some(value) = selected.as_mut() {
        if value.len() > 8000
            || !value
                .bytes()
                .all(|b| b == 32 || b == 33 || (35..=91).contains(&b) || (93..=126).contains(&b))
        {
            return Err(denied());
        }
        if metadata["scopes_supported"]
            .as_array()
            .is_some_and(|v| v.contains(&Value::String("offline_access".into())))
            && !value.split(' ').any(|s| s == "offline_access")
        {
            value.push_str(" offline_access");
        }
    }
    Ok(selected)
}
/// A list of right names as configured or posted; an absent, empty or other value says nothing.
pub(crate) fn rights(value: &Value) -> Option<Vec<String>> {
    let list = value
        .as_array()?
        .iter()
        .filter_map(|v| v.as_str().map(str::to_owned))
        .collect::<Vec<_>>();
    (!list.is_empty()).then_some(list)
}

/// Right names a person or an app may set: scope tokens of RFC 6749, a bounded number of them.
pub(crate) fn right_names(list: &[String]) -> Result<(), ApiError> {
    let token = |name: &String| {
        !name.is_empty()
            && name
                .bytes()
                .all(|b| b == 33 || (35..=91).contains(&b) || (93..=126).contains(&b))
    };
    if list.len() > 64 || !list.iter().all(token) || list.join(" ").len() > 7900 {
        return Err(crate::api::invalid());
    }
    Ok(())
}

/// The rights a person chooses among: those the connection says it needs, else those the service names.
/// `offline_access` is no choice: without it the sign-in would end with the first token.
pub(crate) fn offered(needed: Option<&[String]>, named: Option<&str>) -> Vec<String> {
    match needed {
        Some(list) => list.to_vec(),
        None => named
            .unwrap_or_default()
            .split_ascii_whitespace()
            .filter(|name| *name != "offline_access")
            .map(str::to_owned)
            .collect(),
    }
}

pub(crate) fn callback_issuer(metadata: &Value, value: Option<&str>) -> Result<(), ApiError> {
    if let Some(value) = value {
        if metadata["issuer"] != value {
            return Err(denied());
        }
    } else if metadata["authorization_response_iss_parameter_supported"] == true {
        return Err(denied());
    }
    Ok(())
}

pub(crate) fn registration(
    value: &Value,
    expected: &str,
    redirect: &str,
) -> Result<Value, ApiError> {
    let client = value["client_id"]
        .as_str()
        .filter(|v| crate::mcp_frames::text(v, 4096))
        .ok_or_else(denied)?;
    let method = value["token_endpoint_auth_method"]
        .as_str()
        .unwrap_or("none");
    if !["none", "client_secret_post", "client_secret_basic"].contains(&method) {
        return Err(denied());
    }
    if method != "none"
        && value["client_secret"]
            .as_str()
            .is_none_or(|v| !crate::mcp_frames::text(v, 4096))
    {
        return Err(denied());
    }
    if !value["redirect_uris"].is_null()
        && value["redirect_uris"]
            .as_array()
            .is_none_or(|v| v.len() != 1 || v[0] != redirect)
    {
        return Err(denied());
    }
    let mut output = serde_json::json!({"client_id":client,"token_endpoint_auth_method":method,"redirect_uris":[redirect],"issuer":expected});
    for field in [
        "client_secret",
        "client_id_issued_at",
        "client_secret_expires_at",
        "client_name",
        "grant_types",
        "response_types",
        "scope",
    ] {
        if let Some(value) = value.get(field) {
            output[field] = value.clone();
        }
    }
    Ok(output)
}

/// A client the person created at the service themselves, for a service that signs up no program.
/// The secret is optional: some services hand out an identifier only. `preferred` counts where the service lists
/// no way at all of signing in.
pub(crate) fn own_client(
    id: &str,
    secret: &str,
    metadata: &Value,
    issuer: &str,
    redirect: &str,
    preferred: Option<&str>,
) -> Result<Value, ApiError> {
    let offers = |method: &str| {
        metadata["token_endpoint_auth_methods_supported"]
            .as_array()
            .is_some_and(|v| v.iter().any(|m| m == method))
    };
    // RFC 8414: basic unless the service says otherwise.
    let silent = metadata["token_endpoint_auth_methods_supported"].is_null();
    let method = if secret.is_empty() {
        "none"
    } else if silent && preferred == Some("client_secret_post")
        || offers("client_secret_post") && !offers("client_secret_basic")
    {
        "client_secret_post"
    } else {
        "client_secret_basic"
    };
    let mut value = serde_json::json!({"client_id":id,"token_endpoint_auth_method":method});
    if !secret.is_empty() {
        value["client_secret"] = secret.into();
    }
    let mut client = registration(&value, issuer, redirect)?;
    client["own"] = true.into();
    Ok(client)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn discovery_order_keeps_path_and_endpoint_origins_separate() {
        assert_eq!(
            discovery(
                "https://api.test/tenant/mcp?token=x",
                Some("https://auth.test/resource"),
                false
            )
            .unwrap_or_else(|_| panic!("OAuth protocol contract")),
            [
                "https://auth.test/resource",
                "https://api.test/.well-known/oauth-protected-resource/tenant/mcp",
                "https://api.test/.well-known/oauth-protected-resource"
            ]
        );
        assert_eq!(
            discovery(
                "https://api.test/mcp",
                Some("https://auth.test/tenant/"),
                true
            )
            .unwrap_or_else(|_| panic!("OAuth protocol contract")),
            [
                "https://auth.test/.well-known/oauth-authorization-server/tenant",
                "https://auth.test/.well-known/openid-configuration/tenant",
                "https://auth.test/tenant/.well-known/openid-configuration"
            ]
        );
        assert!(origin("https://api.test/path#secret").is_err());
    }
    #[test]
    fn challenges_never_merge_duplicate_or_broken_security_fields() {
        let mut headers = HeaderMap::new();
        headers.insert(
            "www-authenticate",
            "Bearer resource_metadata=\"https://auth.test/x?a=1,b=2\", scope=\"read write\""
                .parse()
                .unwrap_or_else(|_| panic!("OAuth protocol contract")),
        );
        assert_eq!(
            challenge(&headers).unwrap_or_else(|_| panic!("OAuth protocol contract"))["scope"],
            "read write"
        );
        let mut mixed = HeaderMap::new();
        mixed.insert(
            "www-authenticate",
            "Basic realm=\"mail\", BEARER scope=\"read write\""
                .parse()
                .unwrap_or_else(|_| panic!("header")),
        );
        assert_eq!(
            challenge(&mixed).unwrap_or_else(|_| panic!("mixed challenge"))["scope"],
            "read write"
        );
        headers.append(
            "www-authenticate",
            "Bearer scope=\"extra\""
                .parse()
                .unwrap_or_else(|_| panic!("OAuth protocol contract")),
        );
        assert!(challenge(&headers).is_err());
    }
    #[test]
    fn issuer_resource_and_scope_do_not_expand_authority() {
        let meta = json!({"issuer":"https://auth.test/tenant","authorization_endpoint":"https://auth.test/login","token_endpoint":"https://auth.test/token","response_types_supported":["code"],"scopes_supported":["read","offline_access"],"authorization_response_iss_parameter_supported":true});
        assert!(issuer(&meta, "https://auth.test/tenant").is_ok());
        assert!(issuer(&meta, "https://other.test/tenant").is_err());
        assert!(issuer(&meta, "https://auth.test/tenant/").is_err());
        let mut root = meta.clone();
        root["issuer"] = json!("https://auth.test");
        assert!(issuer(&root, "https://auth.test/").is_ok());
        assert!(callback_issuer(&meta, None).is_err());
        assert!(callback_issuer(&meta, Some("https://auth.test/tenant")).is_ok());
        assert!(callback_issuer(&meta, Some("https://auth.test/tenant/")).is_err());
        assert!(
            resource(
                "https://api.test/mcp",
                &json!({"resource":"https://api.test/mcp/child"})
            )
            .is_err()
        );
        assert_eq!(
            resource(
                "https://api.test/mcp/child",
                &json!({"resource":"https://api.test/mcp"})
            )
            .unwrap_or_else(|_| panic!("OAuth protocol contract")),
            "https://api.test/mcp"
        );
        assert_eq!(
            scopes(Some("write"), &json!({"scopes_supported":["read"]}), &meta)
                .unwrap_or_else(|_| panic!("OAuth protocol contract"))
                .as_deref(),
            Some("write offline_access")
        );
    }
    #[test]
    fn an_own_client_authenticates_the_way_the_service_takes_it() {
        let asked = |secret: &str, offered: Value, preferred: Option<&str>| {
            let metadata = json!({"token_endpoint_auth_methods_supported":offered});
            own_client(
                "id",
                secret,
                &metadata,
                "https://auth.test",
                "https://lumen.test/x",
                preferred,
            )
            .unwrap_or_else(|_| panic!("own client"))["token_endpoint_auth_method"]
                .clone()
        };
        let method = |secret, offered| asked(secret, offered, None);
        assert_eq!(
            method(
                "secret",
                json!(["client_secret_post", "client_secret_basic"])
            ),
            "client_secret_basic"
        );
        assert_eq!(method("secret", Value::Null), "client_secret_basic");
        assert_eq!(
            method("secret", json!(["client_secret_post"])),
            "client_secret_post"
        );
        assert_eq!(method("", Value::Null), "none");
        // What the guide names counts only where the service is silent.
        let post = Some("client_secret_post");
        assert_eq!(asked("secret", Value::Null, post), "client_secret_post");
        assert_eq!(
            asked("secret", json!(["client_secret_basic"]), post),
            "client_secret_basic"
        );
    }
    #[test]
    fn a_registration_cannot_change_callback_or_token_authentication() {
        let redirect = "https://lumen.test/api/services/mcp/oauth/callback";
        let good = json!({"client_id":"client","token_endpoint_auth_method":"none","issuer":"https://injected.test"});
        let saved = registration(&good, "https://auth.test", redirect)
            .unwrap_or_else(|_| panic!("registration"));
        assert_eq!(saved["issuer"], "https://auth.test");
        assert!(
            registration(
                &json!({"client_id":"client","token_endpoint_auth_method":"private_key_jwt"}),
                "https://auth.test",
                redirect
            )
            .is_err()
        );
        assert!(
            registration(
                &json!({"client_id":"client","token_endpoint_auth_method":"client_secret_basic"}),
                "https://auth.test",
                redirect
            )
            .is_err()
        );
        assert!(
            registration(
                &json!({"client_id":"client","redirect_uris":["https://attacker.test/callback"]}),
                "https://auth.test",
                redirect
            )
            .is_err()
        );
    }
}
