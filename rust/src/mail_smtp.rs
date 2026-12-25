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
        "Die SMTP-Verbindung ist gescheitert.",
    )
}
const TURNED_DOWN: &str = "Der Mailanbieter hat die Anmeldung abgelehnt.";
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
    tokio::time::timeout(std::time::Duration::from_secs(30), async {
        if value.contains(['\r', '\n']) {
            return Err(denied());
        }
        io.write_all(value.as_bytes()).await.map_err(|_| denied())?;
        io.write_all(b"\r\n").await.map_err(|_| denied())?;
        io.flush().await.map_err(|_| denied())?;
        reply(io).await
    })
    .await
    .map_err(|_| denied())?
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
        // 4xx says "not now" (454, 421): the sign-in itself was not turned down.
        return Err(if (400..500).contains(&code) {
            denied()
        } else {
            ApiError(StatusCode::BAD_GATEWAY, TURNED_DOWN)
        });
    }
    Ok(())
}
async fn connect(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
) -> Result<
    (
        BufReader<tokio_rustls::client::TlsStream<TcpStream>>,
        Vec<String>,
    ),
    ApiError,
> {
    crate::mail_transport::credentials(username, password)?;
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
    let secured = crate::mail_transport::secure(socket, host).await;
    let mut io = BufReader::new(secured.map_err(|_| denied())?);
    if !starttls && reply(&mut io).await?.0 != 220 {
        return Err(denied());
    }
    let (code, features) = command(&mut io, "EHLO lumen").await?;
    if code != 250 {
        return Err(denied());
    }
    auth(&mut io, &features, username, password, oauth).await?;
    Ok((io, features))
}

pub(crate) async fn verify(
    target: &Value,
    username: &str,
    password: &str,
    oauth: bool,
) -> Result<(), ApiError> {
    tokio::time::timeout(std::time::Duration::from_secs(30), async {
        let (mut io, _) = connect(target, username, password, oauth).await?;
        if command(&mut io, "NOOP").await?.0 != 250 {
            return Err(denied());
        }
        Ok(())
    })
    .await
    .map_err(|_| denied())?
}

pub(crate) enum DeliveryError {
    /// The provider does not have the mail: the reason, without saying that nothing was sent (`inbox_send` says it).
    Refused(&'static str),
    /// No way to the provider for now, and nothing of the mail has gone to it: the only case for a later try.
    Unreached(&'static str),
    /// It may have it: from the closing dot on, when no answer says which.
    Uncertain,
}
/// Every failure before the closing dot. From there on each one is turned into `Uncertain` by hand.
impl From<ApiError> for DeliveryError {
    fn from(error: ApiError) -> Self {
        Self::Refused(error.1)
    }
}

pub(crate) async fn send<G, F>(
    target: &Value,
    credentials: (&str, &str, bool),
    address: &str,
    recipients: &[String],
    mut message: crate::mail_outbound::Message,
    mut progress: G,
) -> Result<(), DeliveryError>
where
    G: FnMut() -> F,
    F: std::future::Future<Output = Result<(), ApiError>>,
{
    use crate::mail_outbound::{Segment, encoded};
    use sha2::{Digest, Sha256};
    let broken = || DeliveryError::Refused("Ein Anhang konnte nicht vollständig gelesen werden.");
    // Nothing is handed over in here: without the closing dot the provider holds no mail.
    let mut io = tokio::time::timeout(std::time::Duration::from_secs(600),async {
        // Up to the signed-in session the server has nothing of the mail, not even its sender.
        let session=tokio::time::timeout(std::time::Duration::from_secs(30),connect(target,credentials.0,credentials.1,credentials.2)).await.unwrap_or_else(|_|Err(denied()));
        let (mut io,features)=match session {
            Ok(session)=>session,
            Err(error) if error.1==TURNED_DOWN=>return Err(error.into()),
            Err(error)=>return Err(DeliveryError::Unreached(error.1)),
        };
        let size=features.iter().find_map(|v|v.split_once(' ').filter(|(key,_)|key.eq_ignore_ascii_case("SIZE")).map(|(_,value)|value));
        if size.and_then(|v|v.parse::<u64>().ok()).is_some_and(|v|v>0 && message.size>v){return Err(DeliveryError::Refused("Die Nachricht überschreitet das Größenlimit des Mailanbieters. Anhänge verkleinern oder als Link teilen und erneut prüfen."));}
        let size_option=if size.is_some(){format!(" SIZE={}",message.size)}else{String::new()};
        if command(&mut io,&format!("MAIL FROM:<{address}>{size_option}")).await?.0!=250{return Err(DeliveryError::Refused("Der Mailanbieter hat den Absender abgelehnt."));}
        for recipient in recipients {
            crate::inbox_identity::address(recipient)?;
            if !matches!(command(&mut io,&format!("RCPT TO:<{recipient}>")).await?.0,250|251){return Err(DeliveryError::Refused("Mindestens ein Empfänger wurde abgelehnt."));}
        }
        progress().await?;
        if command(&mut io,"DATA").await?.0!=354{return Err(DeliveryError::Refused("Der Mailanbieter hat die Übertragung abgelehnt."));}
        let mut sent=0u64;
        while let Some(segment)=message.segments.pop_front(){
            progress().await?;
            match segment {
                Segment::Bytes(bytes)=>{block(&mut io,&bytes).await?;sent+=bytes.len() as u64;},
                Segment::File(file)=>{
                    let expected=file.row["size"].as_u64().ok_or_else(denied)?;
                    let mut object=crate::file_storage::Object::open(file.location,true).await?;
                    if object.size!=expected{return Err(broken());}
                    let mut at=0;let mut carry=Vec::new();let mut digest=Sha256::new();
                    while at<expected {
                        progress().await?;
                        let bytes=object.read(at,57*1024).await?;
                        if bytes.is_empty() || at+bytes.len() as u64>expected {return Err(broken());}
                        at+=bytes.len() as u64;digest.update(&bytes);carry.extend(bytes);
                        let end=carry.len()/57*57;
                        let encoded=encoded(&carry[..end]);block(&mut io,&encoded).await?;sent+=encoded.len() as u64;carry.drain(..end);
                    }
                    if !carry.is_empty(){let bytes=encoded(&carry);block(&mut io,&bytes).await?;sent+=bytes.len() as u64;}
                    let sha=digest.finalize().iter().map(|v|format!("{v:02x}")).collect::<String>();
                    if file.row["sha256"]!=sha {return Err(broken());}
                }
            }
        }
        if sent!=message.size{return Err(broken());}
        progress().await?;
        Ok::<_,DeliveryError>(io)
    }).await.map_err(|_|denied())??;
    // All body data is MIME-base64; headers and delimiters cannot start a dot-only line.
    // From this dot on the provider may have the mail: only its answer says more.
    block(&mut io, b".\r\n")
        .await
        .map_err(|_| DeliveryError::Uncertain)?;
    match tokio::time::timeout(std::time::Duration::from_secs(30), reply(&mut io)).await {
        Ok(Ok((250, _))) => Ok(()),
        // A refusal in so many words: the provider did not take the mail.
        Ok(Ok((400..=599, _))) => Err(DeliveryError::Refused(
            "Der Mailanbieter hat die Nachricht abgelehnt.",
        )),
        _ => Err(DeliveryError::Uncertain),
    }
}

async fn block<T: AsyncWrite + Unpin>(io: &mut T, bytes: &[u8]) -> Result<(), ApiError> {
    tokio::time::timeout(std::time::Duration::from_secs(30), async {
        io.write_all(bytes).await?;
        io.flush().await
    })
    .await
    .map_err(|_| denied())?
    .map_err(|_| denied())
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
