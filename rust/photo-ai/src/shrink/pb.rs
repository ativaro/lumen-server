//! Protobuf wire format, just enough to rewrite an ONNX file. A message is a list of fields;
//! fields nobody touches are written back byte for byte, in their original order.

#[derive(Clone)]
pub enum Value<'a> {
    Varint(u64),
    Fixed64(&'a [u8]),
    Bytes(std::borrow::Cow<'a, [u8]>),
    Fixed32(&'a [u8]),
}

#[derive(Clone)]
pub struct Field<'a> {
    pub number: u32,
    pub value: Value<'a>,
}

pub type Message<'a> = Vec<Field<'a>>;

fn varint(data: &[u8], at: &mut usize) -> Result<u64, String> {
    let mut value = 0u64;
    for shift in (0..64).step_by(7) {
        let byte = *data.get(*at).ok_or("Truncated varint")?;
        *at += 1;
        value |= u64::from(byte & 0x7f) << shift;
        if byte < 0x80 {
            return Ok(value);
        }
    }
    Err("Varint too long".into())
}

fn take<'a>(data: &'a [u8], at: &mut usize, n: usize) -> Result<&'a [u8], String> {
    let end = at.checked_add(n).ok_or("Truncated field")?;
    let part = data.get(*at..end).ok_or("Truncated field")?;
    *at = end;
    Ok(part)
}

pub fn read(data: &[u8]) -> Result<Message<'_>, String> {
    let mut at = 0;
    let mut fields = Vec::new();
    while at < data.len() {
        let key = varint(data, &mut at)?;
        let value = match key & 7 {
            0 => Value::Varint(varint(data, &mut at)?),
            1 => Value::Fixed64(take(data, &mut at, 8)?),
            2 => {
                let n = usize::try_from(varint(data, &mut at)?).map_err(|_| "Field too long")?;
                Value::Bytes(take(data, &mut at, n)?.into())
            }
            5 => Value::Fixed32(take(data, &mut at, 4)?),
            other => return Err(format!("Unsupported wire type {other}")),
        };
        let number = u32::try_from(key >> 3).map_err(|_| "Bad field number")?;
        fields.push(Field { number, value });
    }
    Ok(fields)
}

fn put_varint(out: &mut Vec<u8>, mut value: u64) {
    while value >= 0x80 {
        out.push(value as u8 | 0x80);
        value >>= 7;
    }
    out.push(value as u8);
}

pub fn write(fields: &[Field<'_>]) -> Vec<u8> {
    let mut out = Vec::new();
    for field in fields {
        let key = u64::from(field.number) << 3;
        match &field.value {
            Value::Varint(v) => {
                put_varint(&mut out, key);
                put_varint(&mut out, *v);
            }
            Value::Fixed64(b) => {
                put_varint(&mut out, key | 1);
                out.extend_from_slice(b);
            }
            Value::Bytes(b) => {
                put_varint(&mut out, key | 2);
                put_varint(&mut out, b.len() as u64);
                out.extend_from_slice(b);
            }
            Value::Fixed32(b) => {
                put_varint(&mut out, key | 5);
                out.extend_from_slice(b);
            }
        }
    }
    out
}

pub fn int<'a>(number: u32, v: u64) -> Field<'a> {
    Field {
        number,
        value: Value::Varint(v),
    }
}
pub fn bytes<'a>(number: u32, b: impl Into<std::borrow::Cow<'a, [u8]>>) -> Field<'a> {
    Field {
        number,
        value: Value::Bytes(b.into()),
    }
}
pub fn text<'a>(number: u32, s: &str) -> Field<'a> {
    bytes(number, s.as_bytes().to_vec())
}

/// The contents of every length-delimited field with this number.
pub fn all<'m>(message: &'m [Field<'_>], number: u32) -> impl Iterator<Item = &'m [u8]> {
    message
        .iter()
        .filter(move |f| f.number == number)
        .filter_map(|f| match &f.value {
            Value::Bytes(b) => Some(&b[..]),
            _ => None,
        })
}
pub fn first<'m>(message: &'m [Field<'_>], number: u32) -> Option<&'m [u8]> {
    all(message, number).next()
}
pub fn string(message: &[Field<'_>], number: u32) -> String {
    String::from_utf8_lossy(first(message, number).unwrap_or_default()).into_owned()
}
/// Repeated integers, packed or one by one.
pub fn ints(message: &[Field<'_>], number: u32) -> Result<Vec<u64>, String> {
    let mut values = Vec::new();
    for field in message.iter().filter(|f| f.number == number) {
        match &field.value {
            Value::Varint(v) => values.push(*v),
            Value::Bytes(b) => {
                let mut at = 0;
                while at < b.len() {
                    values.push(varint(b, &mut at)?);
                }
            }
            _ => return Err("Expected integers".into()),
        }
    }
    Ok(values)
}
