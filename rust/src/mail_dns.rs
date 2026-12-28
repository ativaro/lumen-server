//! DNS for mail sender verification and account setup.
use std::net::SocketAddr;
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
};

/// The name server this machine asks.
fn resolver() -> Option<SocketAddr> {
    #[cfg(debug_assertions)]
    if let Some(test) = std::env::var_os("LUMEN_TEST_DNS") {
        return test.to_str()?.parse().ok();
    }
    std::fs::read_to_string("/etc/resolv.conf")
        .ok()?
        .lines()
        .filter_map(|line| line.strip_prefix("nameserver"))
        .find_map(|rest| rest.trim().parse::<std::net::IpAddr>().ok())
        .map(|address| SocketAddr::new(address, 53))
}

/// Length-prefixed DNS over TCP. Callers bound the whole exchange with a deadline.
pub(crate) async fn query<T>(
    name: &str,
    kind: u8,
    parse: impl FnOnce(&[u8], [u8; 2], &[u8]) -> Option<T>,
) -> Option<T> {
    use ring::rand::SecureRandom;
    let mut id = [0u8; 2];
    ring::rand::SystemRandom::new().fill(&mut id).ok()?;
    let mut question = Vec::new();
    for label in name.split('.') {
        question.push(u8::try_from(label.len()).ok()?);
        question.extend_from_slice(label.as_bytes());
    }
    question.extend_from_slice(&[0, 0, kind, 0, 1]);
    let mut query = vec![id[0], id[1], 1, 0, 0, 1, 0, 0, 0, 0, 0, 0];
    query.extend_from_slice(&question);
    let mut stream = TcpStream::connect(resolver()?).await.ok()?;
    let mut framed = u16::try_from(query.len()).ok()?.to_be_bytes().to_vec();
    framed.extend(query);
    stream.write_all(&framed).await.ok()?;
    let length = stream.read_u16().await.ok()?;
    let mut answer = vec![0; usize::from(length)];
    stream.read_exact(&mut answer).await.ok()?;
    parse(&answer, id, &question)
}

/// Expand a DNS owner name, retaining label boundaries. Compression can only
/// point into an earlier part of the packet, never back into the name being read.
fn owner(packet: &[u8], at: &mut usize) -> Option<Vec<u8>> {
    let mut name = Vec::new();
    let mut cursor = *at;
    let mut end = packet.len();
    loop {
        let length = usize::from(*packet.get(cursor)?);
        if length & 0xc0 == 0xc0 {
            if cursor + 2 > end {
                return None;
            }
            if end == packet.len() {
                *at = cursor + 2;
            }
            end = cursor;
            cursor = ((length & 0x3f) << 8) | usize::from(*packet.get(cursor + 1)?);
            if cursor < 12 || cursor >= end {
                return None;
            }
            continue;
        }
        if length > 63 || cursor + 1 + length > end || name.len() + 1 + length > 255 {
            return None;
        }
        name.extend_from_slice(packet.get(cursor..cursor + 1 + length)?);
        cursor += 1 + length;
        if length == 0 {
            if end == packet.len() {
                *at = cursor
            }
            return Some(name);
        }
    }
}

/// The requested SRV records, with their RDATA left intact.
fn records(answer: &[u8], id: [u8; 2], question: &[u8]) -> Option<Vec<Vec<u8>>> {
    let number = |at: usize| Some(u16::from_be_bytes([*answer.get(at)?, *answer.get(at + 1)?]));
    let name = question.get(..question.len().checked_sub(4)?)?;
    let asked = answer.get(12..12 + question.len())?;
    if answer.get(..2)? != id
        || answer.get(2)? & 0xfa != 0x80 // response to a standard query, not truncated
        || number(4)? != 1
        || !asked.eq_ignore_ascii_case(question)
    {
        return None;
    }
    match answer.get(3)? & 0x0f {
        0 => {}
        3 => return Some(vec![]),
        _ => return None,
    }
    let mut aliases = std::collections::HashMap::new();
    let mut at = 12 + question.len();
    let mut found = Vec::new();
    for _ in 0..number(6)? {
        let record = owner(answer, &mut at)?;
        let (kind, length) = (number(at)?, usize::from(number(at + 8)?));
        let class = number(at + 2)?;
        at += 10;
        let mut start = at;
        let data = answer.get(at..at + length)?;
        at += length;
        if class != 1 {
            continue;
        }
        if kind == 5 {
            let target = owner(answer, &mut start)?;
            if start != at {
                return None;
            }
            aliases.insert(record.to_ascii_lowercase(), target.to_ascii_lowercase());
        } else if kind == 33 {
            found.push((record, data));
        }
    }
    // A CNAME may follow its SRV records. Stay in this answer and reject cycles.
    let original = name.to_ascii_lowercase();
    let mut expected = &original;
    for _ in 0..aliases.len() {
        let Some(target) = aliases.get(expected) else {
            break;
        };
        expected = target;
    }
    if aliases.contains_key(expected) {
        return None;
    }
    Some(
        found
            .into_iter()
            .filter(|(record, _)| record.eq_ignore_ascii_case(expected))
            .map(|(_, data)| data.to_vec())
            .collect(),
    )
}

pub(crate) async fn services(name: &str) -> Vec<Vec<u8>> {
    if name.len() > 253 {
        return Vec::new();
    }
    crate::held::network();
    query(name, 33, records).await.unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn srv_answers_must_belong_to_the_question_and_be_complete() {
        let question = b"\x04mail\x07example\0\0\x21\0\x01";
        let mut answer = vec![7, 9, 0x81, 0x80, 0, 1, 0, 1, 0, 0, 0, 0];
        answer.extend(question);
        answer.extend(b"\x04mail\xc0\x11\0\x21\0\x01\0\0\0\x3c\0\x07\0\0\0\0\0\0\0");
        assert_eq!(records(&answer, [7, 9], question), Some(vec![vec![0; 7]]));
        answer[2] |= 2;
        assert!(records(&answer, [7, 9], question).is_none());
        answer[2] &= !2;
        answer[12 + question.len() + 1] = b'f';
        assert_eq!(records(&answer, [7, 9], question), Some(vec![]));
    }

    #[test]
    fn srv_and_cname_can_arrive_in_either_order() {
        let question = b"\x04mail\x07example\0\0\x21\0\x01";
        let cname = b"\xc0\x0c\0\x05\0\x01\0\0\0\x3c\0\x06\x03srv\xc0\x11".as_slice();
        let srv = b"\x03SRV\xc0\x11\0\x21\0\x01\0\0\0\x3c\0\x07\0\0\0\0\0\0\0".as_slice();
        for pair in [[cname, srv], [srv, cname]] {
            let mut answer = vec![7, 9, 0x81, 0x80, 0, 1, 0, 2, 0, 0, 0, 0];
            answer.extend(question);
            answer.extend(pair.concat());
            assert_eq!(records(&answer, [7, 9], question), Some(vec![vec![0; 7]]));
        }
    }
}
