//! Deterministic build-time conversion of the pinned Apache-2.0 SigLIP 2 text model.
//! Replace its embedding lookup with an input and store MatMul weights in 8-bit
//! blocks of 32. Preserve field order and unknown protobuf fields for reproducible pins.
use crate::{
    model,
    siglip::{self, WIDTH},
    table, text,
};
use std::path::Path;
mod pb;
use pb::{Field, Message, Value};
use std::collections::HashMap;

const BLOCK: usize = 32;
const TABLE: &str = "text_model.embeddings.token_embedding.weight";
const INPUT: &str = "token_embeds";
const NOTE: &str = "Changed by Lumen from the ONNX text model of google/siglip2-base-patch16-224 \
(Apache License 2.0): the word table is moved to a separate file in 8 bits, weights are stored smaller.";
const FLOAT: u64 = 1;
const UINT8: u64 = 2;

type R<T> = Result<T, String>;

fn floats(tensor: &Message<'_>) -> R<Vec<f32>> {
    let raw = pb::first(tensor, 9).ok_or("Tensor without raw data")?;
    if pb::ints(tensor, 2)? != [FLOAT] || raw.len() % 4 != 0 {
        return Err("Not a float tensor".into());
    }
    Ok(raw
        .as_chunks::<4>()
        .0
        .iter()
        .map(|b| f32::from_le_bytes(*b))
        .collect())
}

fn tensor<'a>(name: &str, dims: &[usize], kind: u64, raw: Vec<u8>) -> Field<'a> {
    let mut t: Message = dims.iter().map(|d| pb::int(1, *d as u64)).collect();
    t.extend([pb::int(2, kind), pb::text(8, name), pb::bytes(9, raw)]);
    pb::bytes(5, pb::write(&t))
}

fn attribute<'a>(name: &str, value: u64) -> Field<'a> {
    pb::bytes(
        5,
        pb::write(&[pb::text(1, name), pb::int(3, value), pb::int(20, 2)]),
    )
}

/// ValueInfoProto of a float tensor [batch_size, sequence_length, 768].
fn embeds_input<'a>() -> Field<'a> {
    let named = |n: &str| pb::bytes(1, pb::write(&[pb::text(2, n)]));
    let shape = pb::write(&[
        named("batch_size"),
        named("sequence_length"),
        pb::bytes(1, pb::write(&[pb::int(1, WIDTH as u64)])),
    ]);
    let tensor_type = pb::write(&[pb::int(1, FLOAT), pb::bytes(2, shape)]);
    let kind = pb::write(&[pb::bytes(1, tensor_type)]);
    pb::bytes(11, pb::write(&[pb::text(1, INPUT), pb::bytes(2, kind)]))
}

fn quantize(x: f32, scale: f32) -> i8 {
    if scale > 0.0 {
        (x / scale).round() as i8
    } else {
        0
    }
}

/// Decode one row at a time, without a second copy of the full embedding table.
fn table_bytes(tensor: &Message<'_>) -> R<Vec<u8>> {
    let raw = pb::first(tensor, 9).ok_or("Missing word table data")?;
    if pb::ints(tensor, 1)? != [table::ROWS as u64, WIDTH as u64]
        || pb::ints(tensor, 2)? != [FLOAT]
        || raw.len() != table::ROWS * WIDTH * 4
    {
        return Err("Unexpected word table".into());
    }
    let mut out = Vec::with_capacity(table::ROWS * (4 + WIDTH));
    for row in raw.as_chunks::<{ WIDTH * 4 }>().0 {
        let values = row
            .as_chunks::<4>()
            .0
            .iter()
            .map(|b| f32::from_le_bytes(*b));
        let scale = values.clone().map(f32::abs).fold(0., f32::max) / 127.;
        out.extend_from_slice(&scale.to_le_bytes());
        out.extend(values.map(|x| quantize(x, scale) as u8));
    }
    Ok(out)
}

/// MatMulNBits stores columns consecutively, with an implied zero point of 128.
fn nbits(w: &[f32], k: usize, n: usize) -> (Vec<u8>, Vec<u8>, [usize; 3]) {
    let blocks = k.div_ceil(BLOCK);
    let mut data = vec![128; n * blocks * BLOCK];
    let mut scales = Vec::with_capacity(n * blocks * 4);
    for column in 0..n {
        for b in 0..blocks {
            let part = b * BLOCK..k.min((b + 1) * BLOCK);
            let max = part
                .clone()
                .fold(0f32, |m, row| m.max(w[row * n + column].abs()));
            let scale = max / 127.;
            scales.extend_from_slice(&scale.to_le_bytes());
            let start = (column * blocks + b) * BLOCK;
            for (i, row) in part.enumerate() {
                data[start + i] = quantize(w[row * n + column], scale) as u8 ^ 128;
            }
        }
    }
    (data, scales, [n, blocks, BLOCK])
}

fn convert(model: &Message<'_>, target: &Path) -> R<()> {
    let graph = pb::read(pb::first(model, 7).ok_or("No graph")?)?;
    let mut initializers: HashMap<String, Message<'_>> = HashMap::new();
    for data in pb::all(&graph, 5) {
        let t = pb::read(data)?;
        initializers.insert(pb::string(&t, 8), t);
    }
    let words = table_bytes(initializers.get(TABLE).ok_or("Missing word table")?)?;
    save(target, table::FILE, &words)?;
    drop(words);
    let mut nodes = Vec::new();
    for data in pb::all(&graph, 1) {
        nodes.push(pb::read(data)?);
    }
    let inputs = |n: &Message<'_>| {
        pb::all(n, 1)
            .map(|x| String::from_utf8_lossy(x).into_owned())
            .collect::<Vec<_>>()
    };

    // The cut. Only the look-up and the sequence length may read the word numbers.
    let users: Vec<usize> = (0..nodes.len())
        .filter(|i| inputs(&nodes[*i]).iter().any(|x| x == "input_ids"))
        .collect();
    let [shape, gather] = users[..] else {
        return Err(format!("input_ids is read by {} nodes", users.len()));
    };
    if pb::string(&nodes[shape], 4) != "Shape"
        || pb::string(&nodes[gather], 4) != "Gather"
        || inputs(&nodes[gather]) != [TABLE, "input_ids"]
    {
        return Err("Unexpected readers of input_ids".into());
    }
    // Shape(input_ids) is only asked for dimension 1, which token_embeds [batch, sequence, 768] keeps.
    let length = pb::string(&nodes[shape], 2);
    for n in nodes.iter().filter(|n| inputs(n).contains(&length)) {
        let index = inputs(n)[1].clone();
        let value = initializers.get(&index).and_then(|t| pb::first(t, 9));
        if pb::string(n, 4) != "Gather" || value != Some(&1i64.to_le_bytes()[..]) {
            return Err("Shape(input_ids) is used for more than the sequence length".into());
        }
    }
    let looked_up = pb::string(&nodes[gather], 2);
    if inputs_used(&nodes, TABLE) != 1 {
        return Err("Word table has other readers".into());
    }

    // New nodes and the weights that change.
    let mut changed: HashMap<String, Vec<Field<'_>>> = HashMap::new();

    let mut out_nodes: Vec<Field<'_>> = Vec::new();
    let mut weights = 0;
    for (i, node) in nodes.iter().enumerate() {
        if i == gather {
            continue;
        }
        let mut names = inputs(node);
        for name in &mut names {
            if i == shape && name == "input_ids" || *name == looked_up {
                *name = INPUT.into();
            }
        }
        let mut node = node.clone();
        let weight = (pb::string(&node, 4) == "MatMul" && names.len() == 2)
            .then(|| initializers.get(&names[1]))
            .flatten();
        if let Some(weight) = weight {
            let dims = pb::ints(weight, 1)?;
            let [k, n] = dims[..] else {
                return Err("Weight is not a matrix".into());
            };
            let (k, n) = (k as usize, n as usize);
            let name = names[1].clone();
            if inputs_used(&nodes, &name) != 1 {
                return Err(format!("Weight {name} is shared"));
            }
            weights += 1;

            let (data, scales, shape) = nbits(&floats(weight)?, k, n);
            let (q, s) = (format!("{name}_q"), format!("{name}_scales"));
            changed.insert(
                name,
                vec![
                    tensor(&q, &shape, UINT8, data),
                    tensor(&s, &[n * shape[1]], FLOAT, scales),
                ],
            );
            names[1] = q;
            names.push(s);
            node.retain(|f| f.number != 4 && f.number != 7 && f.number != 5);
            node.extend([
                pb::text(4, "MatMulNBits"),
                attribute("K", k as u64),
                attribute("N", n as u64),
                attribute("bits", 8),
                attribute("block_size", BLOCK as u64),
                // 1 = keep the activations in f32. 4 would round them to bytes too.
                attribute("accuracy_level", 1),
                pb::text(7, "com.microsoft"),
            ]);
        }
        // Inputs are written first, as in the original.
        node.retain(|f| f.number != 1);
        let mut rebuilt: Message = names.iter().map(|x| pb::text(1, x)).collect();
        rebuilt.extend(node);
        out_nodes.push(pb::bytes(1, pb::write(&rebuilt)));
    }
    if weights != 72 {
        return Err(format!("Expected 72 weight matrices, found {weights}"));
    }

    let mut out: Message = Vec::new();
    let mut nodes_written = false;
    for field in &graph {
        let Value::Bytes(data) = &field.value else {
            out.push(field.clone());
            continue;
        };
        match field.number {
            1 => {
                if !nodes_written {
                    out.append(&mut out_nodes);
                    nodes_written = true;
                }
            }
            5 => {
                let name = pb::string(&pb::read(data)?, 8);
                if name == TABLE {
                    continue;
                }
                match changed.remove(&name) {
                    Some(new) => out.extend(new),
                    None => out.push(field.clone()),
                }
            }
            11 if pb::string(&pb::read(data)?, 1) == "input_ids" => out.push(embeds_input()),
            13 if pb::string(&pb::read(data)?, 1) == looked_up => {}
            _ => out.push(field.clone()),
        }
    }
    let mut result: Message = Vec::new();
    for field in model {
        match field.number {
            6 => {}
            7 => {
                result.push(pb::text(6, NOTE));
                result.push(pb::bytes(7, pb::write(&out)));
            }
            _ => result.push(field.clone()),
        }
    }

    result.push(pb::bytes(
        8,
        pb::write(&[pb::text(1, "com.microsoft"), pb::int(2, 1)]),
    ));
    save(target, text::MODEL, &pb::write(&result))
}

fn inputs_used(nodes: &[Message<'_>], name: &str) -> usize {
    nodes
        .iter()
        .flat_map(|n| pb::all(n, 1))
        .filter(|x| *x == name.as_bytes())
        .count()
}

fn save(target: &Path, pin: (&str, &str), bytes: &[u8]) -> R<()> {
    use sha2::{Digest, Sha256};
    model::check_digest(pin, &Sha256::digest(bytes))?;
    std::fs::write(target.join(pin.0), bytes).map_err(|e| e.to_string())
}

pub fn run(source: &Path, target: &Path) -> R<()> {
    std::fs::create_dir_all(target).map_err(|e| e.to_string())?;
    let bytes = model::verified(source, siglip::TEXT)?;
    convert(&pb::read(&bytes)?, target)?;
    std::fs::write(
        target.join(siglip::TOKENIZER.0),
        model::verified(source, siglip::TOKENIZER)?,
    )
    .map_err(|e| e.to_string())
}
