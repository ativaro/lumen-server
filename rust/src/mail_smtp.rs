//! Bounded SMTP authentication over verified TLS. No protocol traffic is logged.
use crate::api::ApiError;
use axum::http::StatusCode;
use base64::Engine;
use hmac::{KeyInit, Mac};
use serde_json::Value;
use tokio::{
    io::{AsyncBufRead, AsyncBufReadExt, AsyncWrite, AsyncWriteExt, BufReader},
    net::TcpStream,
};

fn denied() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Die SMTP-Verbindung konnte nicht geprüft werden.",
    )
}
async fn reply<T: AsyncBufRead + Unpin>(io: &mut T) -> Result<(u16, Vec<String>), ApiError> {
    let mut lines = Vec::new();
    let mut expected = None;
    for _ in 0..100 {
        let mut line = Vec::new();
        loop {
            let available = io.fill_buf().await.map_err(|_| denied())?;
            if available.is_empty() {
                return Err(denied());
            }
            let end = available
                .iter()
                .position(|b| *b == b'\n')
                .map(|i| i + 1)
                .unwrap_or(available.len());
            if line.len() + end > 8192 {
                return Err(denied());
            }
            line.extend_from_slice(&available[..end]);
            io.consume(end);
            if line.ends_with(b"\n") {
                break;
            }
        }
        if line.len() < 6
            || !line.ends_with(b"\r\n")
            || !line[..3].iter().all(u8::is_ascii_digit)
            || !matches!(line[3], b' ' | b'-')
        {
            return Err(denied());
        }
        let code = std::str::from_utf8(&line[..3])
            .map_err(|_| denied())?
            .parse::<u16>()
            .map_err(|_| denied())?;
        if expected.is_some_and(|v| v != code) {
            return Err(denied());
        }
        expected = Some(code);
        lines.push(String::from_utf8_lossy(&line[4..line.len() - 2]).into_owned());
        if line[3] == b' ' {
            return Ok((code, lines));
        }
    }
    Err(denied())
}
async fn command<T: AsyncBufRead + AsyncWrite + Unpin>(
    io: &mut T,
    value: &str,
) -> Result<(u16, Vec<String>), ApiError> {
    if value.contains(['\r', '\n']) {
        return Err(denied());
    }
    io.write_all(value.as_bytes()).await.map_err(|_| denied())?;
    io.write_all(b"\r\n").await.map_err(|_| denied())?;
    io.flush().await.map_err(|_| denied())?;
    reply(io).await
}
async fn auth<T: AsyncBufRead + AsyncWrite + Unpin>(
    io: &mut T,
    features: &[String],
    username: &str,
    password: &str,
    oauth: bool,
) -> Result<(), ApiError> {
    let encode = |value: &[u8]| base64::engine::general_purpose::STANDARD.encode(value);
    let methods = features
        .iter()
        .map(|v| v.to_ascii_uppercase())
        .filter_map(|v| {
            v.strip_prefix("AUTH ")
                .or_else(|| v.strip_prefix("AUTH="))
                .map(str::to_owned)
        })
        .flat_map(|v| v.split_whitespace().map(str::to_owned).collect::<Vec<_>>())
        .collect::<Vec<_>>();
    let (code, _) = if oauth {
        let (code, lines) = command(
            io,
            &format!(
                "AUTH XOAUTH2 {}",
                encode(format!("user={username}\x01auth=Bearer {password}\x01\x01").as_bytes())
            ),
        )
        .await?;
        if code == 334 {
            command(io, "").await?
        } else {
            (code, lines)
        }
    } else if methods.iter().any(|v| v == "CRAM-MD5") {
        let (code, challenge) = command(io, "AUTH CRAM-MD5").await?;
        if code != 334 || challenge.len() != 1 {
            return Err(denied());
        }
        let challenge = base64::engine::general_purpose::STANDARD
            .decode(&challenge[0])
            .map_err(|_| denied())?;
        let mut mac =
            hmac::Hmac::<md5::Md5>::new_from_slice(password.as_bytes()).map_err(|_| denied())?;
        mac.update(&challenge);
        let digest = mac
            .finalize()
            .into_bytes()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>();
        command(io, &encode(format!("{username} {digest}").as_bytes())).await?
    } else if methods.iter().any(|v| v == "PLAIN") {
        let response = encode(format!("\0{username}\0{password}").as_bytes());
        let value = command(io, &format!("AUTH PLAIN {response}")).await?;
        if value.0 == 334 {
            command(io, &response).await?
        } else {
            value
        }
    } else if methods.iter().any(|v| v == "LOGIN") {
        if command(io, "AUTH LOGIN").await?.0 != 334
            || command(io, &encode(username.as_bytes())).await?.0 != 334
        {
            return Err(denied());
        }
        command(io, &encode(password.as_bytes())).await?
    } else {
        return Err(denied());
    };
    if code != 235 {
        return Err(denied());
    }
    Ok(())
}
pub(crate) async fn verify(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
) -> Result<(), ApiError> {
    crate::mail_transport::credentials(username, password)?;
    tokio::time::timeout(std::time::Duration::from_secs(30), async {
        let host = target["host"]
            .as_str()
            .filter(|v| {
                !v.is_empty()
                    && v.len() <= 253
                    && v.bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b".-:[]".contains(&b))
            })
            .ok_or_else(denied)?;
        let port = target["port"]
            .as_u64()
            .and_then(|p| u16::try_from(p).ok())
            .filter(|p| *p > 0)
            .ok_or_else(denied)?;
        let address = *crate::service_config::addresses(host.trim_matches(['[', ']']), port)
            .await?
            .first()
            .ok_or_else(denied)?;
        let socket = tokio::time::timeout(
            std::time::Duration::from_secs(10),
            TcpStream::connect(address),
        )
        .await
        .map_err(|_| denied())?
        .map_err(|_| denied())?;
        let starttls = match target["tls"].as_str() {
            Some("ssl") => false,
            Some("starttls") => true,
            _ => return Err(denied()),
        };
        let socket = if starttls {
            let mut plain = BufReader::new(socket);
            if reply(&mut plain).await?.0 != 220
                || command(&mut plain, "EHLO lumen").await?.0 != 250
                || command(&mut plain, "STARTTLS").await?.0 != 220
                || !plain.buffer().is_empty()
            {
                return Err(denied());
            }
            plain.into_inner()
        } else {
            socket
        };
        let mut io = BufReader::new(crate::mail_transport::secure(socket, host).await?);
        if !starttls && reply(&mut io).await?.0 != 220 {
            return Err(denied());
        }
        let (code, features) = command(&mut io, "EHLO lumen").await?;
        if code != 250 {
            return Err(denied());
        }
        auth(&mut io, &features, username, password, oauth).await?;
        if command(&mut io, "NOOP").await?.0 != 250 {
            return Err(denied());
        }
        Ok(())
    })
    .await
    .map_err(|_| denied())?
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn malformed_smtp_replies_are_bounded() {
        for source in [
            b"250 ready\n".to_vec(),
            b"250-first\r\n550 changed\r\n".to_vec(),
            vec![b'x'; 9000],
            b"250-begin\r\n".repeat(101),
        ] {
            assert!(reply(&mut source.as_slice()).await.is_err());
        }
        assert_eq!(
            reply(&mut b"250-one\r\n250 two\r\n".as_slice())
                .await
                .unwrap_or_else(|_| panic!("valid SMTP reply"))
                .1,
            vec!["one", "two"]
        );
    }
}
