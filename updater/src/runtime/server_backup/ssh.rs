//! Read the offered public key and disconnect before authentication. Only the
//! subsequent, pinned rclone connection authenticates the peer and logs in.
use super::*;
use lumen_ssh_host_key::{fingerprint, host_key};
use tokio::io::{AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;

const KEX: &str = "curve25519-sha256,curve25519-sha256@libssh.org";
const KEYS: &str = "ssh-ed25519,ecdsa-sha2-nistp256,ecdsa-sha2-nistp384,ecdsa-sha2-nistp521,rsa-sha2-512,rsa-sha2-256";
const CIPHERS: &str = "aes128-ctr,aes256-ctr,aes128-gcm@openssh.com,aes256-gcm@openssh.com,chacha20-poly1305@openssh.com";
const MACS: &str =
    "hmac-sha2-256,hmac-sha2-512,hmac-sha2-256-etm@openssh.com,hmac-sha2-512-etm@openssh.com";
const INVALID: &str = device::HANDSHAKE;
type Stream = BufReader<TcpStream>;

fn string(out: &mut Vec<u8>, data: &[u8]) {
    out.extend((data.len() as u32).to_be_bytes());
    out.extend(data);
}

async fn send(stream: &mut Stream, mut data: Vec<u8>) -> Result<()> {
    // RFC 4253 section 6. Random padding, at least four bytes, aligned to eight.
    let padding = 4 + (8 - (data.len() + 9) % 8) % 8;
    stream.write_u32((1 + data.len() + padding) as u32).await?;
    stream.write_u8(padding as u8).await?;
    let start = data.len();
    data.resize(start + padding, 0);
    SystemRandom::new()
        .fill(&mut data[start..])
        .ok()
        .context(INVALID)?;
    stream.write_all(&data).await?;
    Ok(())
}

async fn packet(stream: &mut Stream) -> Result<Vec<u8>> {
    loop {
        let len = stream.read_u32().await? as usize;
        ensure!(
            (12..=35000).contains(&len) && (len + 4).is_multiple_of(8),
            INVALID
        );
        let padding = stream.read_u8().await? as usize;
        ensure!(padding >= 4 && len > padding + 1, INVALID);
        let mut data = vec![0; len - 1];
        stream.read_exact(&mut data).await?;
        data.truncate(data.len() - padding);
        if !matches!(data[0], 2 | 4) {
            return Ok(data);
        }
    }
}

fn field<'a>(bytes: &mut &'a [u8]) -> Result<&'a [u8]> {
    let len = u32::from_be_bytes(bytes.get(..4).context(INVALID)?.try_into()?) as usize;
    *bytes = &bytes[4..];
    let (v, rest) = bytes.split_at_checked(len).context(INVALID)?;
    *bytes = rest;
    Ok(v)
}

async fn exchange(mut stream: Stream) -> Result<Value> {
    stream.write_all(b"SSH-2.0-Lumen\r\n").await?;
    loop {
        let mut line = Vec::new();
        while line.last() != Some(&b'\n') {
            ensure!(line.len() < 255, INVALID);
            line.push(stream.read_u8().await?);
        }
        if line.starts_with(b"SSH-") {
            ensure!(
                line.starts_with(b"SSH-2.0-") || line.starts_with(b"SSH-1.99-"),
                INVALID
            );
            break;
        }
    }
    let mut init = vec![20; 17];
    let random = SystemRandom::new();
    random.fill(&mut init[1..]).ok().context(INVALID)?;
    for list in [
        KEX, KEYS, CIPHERS, CIPHERS, MACS, MACS, "none", "none", "", "",
    ] {
        string(&mut init, list.as_bytes());
    }
    init.extend([0; 5]);
    send(&mut stream, init).await?;
    let server = packet(&mut stream).await?;
    ensure!(server[0] == 20, INVALID);
    let mut offers = server.get(17..).context(INVALID)?;
    let mut guessed = true;
    for supported in [KEX, KEYS] {
        let list = std::str::from_utf8(field(&mut offers)?)
            .ok()
            .context(INVALID)?;
        let chosen = supported
            .split(',')
            .find(|s| list.split(',').any(|v| v == *s))
            .context(device::WEAK)?;
        guessed &= list.split(',').next() == Some(chosen);
    }
    for _ in 0..8 {
        field(&mut offers)?;
    }
    if offers.first() == Some(&1) && !guessed {
        packet(&mut stream).await?;
    }
    let key = ring::agreement::EphemeralPrivateKey::generate(&ring::agreement::X25519, &random)
        .ok()
        .context(INVALID)?;
    let mut request = vec![30];
    string(
        &mut request,
        key.compute_public_key().ok().context(INVALID)?.as_ref(),
    );
    send(&mut stream, request).await?;
    let reply = packet(&mut stream).await?;
    ensure!(reply[0] == 31, INVALID);
    let blob = field(&mut &reply[1..])?;
    let kind = std::str::from_utf8(field(&mut &blob[..])?)
        .ok()
        .context(INVALID)?;
    let key =
        host_key(&format!("{kind} {}", BASE64_STANDARD.encode(blob))).context(device::WEAK)?;
    Ok(json!({"host_key":key,"fingerprint":fingerprint(&key)}))
}

pub(super) async fn offered(rt: &Runtime, address: &str, port: u16) -> Result<Value> {
    device::address(address, port)?;
    tokio::time::timeout(rt.minute, async {
        let peers: Vec<_> = tokio::net::lookup_host((address, port))
            .await
            .context(device::NAME)?
            .collect();
        ensure!(!peers.is_empty(), device::NAME);
        let stream = TcpStream::connect(peers.as_slice())
            .await
            .context(device::OFFLINE)?;
        // A broken line or an odd answer has no sentence of its own; a refused key has.
        exchange(BufReader::new(stream))
            .await
            .map_err(|error| match error.is::<&'static str>() {
                true => error,
                false => error.context(INVALID),
            })
    })
    .await
    .context(device::OFFLINE)?
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::AsyncBufReadExt;

    // An RSA key below 3072 bits: address and port are right, so it is the key the person has to hear about.
    #[tokio::test]
    async fn a_key_lumen_does_not_take_is_named_as_such() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        tokio::spawn(async move {
            let mut stream = BufReader::new(listener.accept().await.unwrap().0);
            stream.write_all(b"SSH-2.0-x\r\n").await.unwrap();
            stream.read_line(&mut String::new()).await.unwrap();
            let mut offers = vec![20; 17];
            for list in [
                "curve25519-sha256",
                "rsa-sha2-256",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
            ] {
                string(&mut offers, list.as_bytes());
            }
            offers.extend([0; 5]);
            send(&mut stream, offers).await.unwrap();
            packet(&mut stream).await.unwrap();
            packet(&mut stream).await.unwrap();
            let mut blob = Vec::new();
            for part in [&b"ssh-rsa"[..], &[1, 0, 1], &[0x80; 256]] {
                string(&mut blob, part);
            }
            let mut reply = vec![31];
            string(&mut reply, &blob);
            send(&mut stream, reply).await.unwrap();
        });
        let rt = crate::tests::data_folder("weak-key", 1);
        let error = offered(&rt, "127.0.0.1", port).await.unwrap_err();
        assert_eq!(
            error.downcast_ref::<&str>().copied(),
            Some(device::WEAK),
            "{error:#}"
        );
    }
}
