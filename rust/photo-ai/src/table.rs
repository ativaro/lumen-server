//! Only the tokenizer's selected rows enter memory after the initial checksum pass.
use crate::{model, siglip::WIDTH};
use sha2::{Digest, Sha256};
use std::{fs::File, io::Read, os::unix::fs::FileExt, path::Path};

pub const FILE: (&str, &str) = (
    "token_table.bin",
    "b844e3e3f1928e0eb470e65a5621e6e9d41f182d9896d592f63ab97774311405",
);
pub const ROWS: usize = 256_000;
const ROW: usize = 4 + WIDTH;

pub struct Table(File);

impl Table {
    pub fn open(models: &Path) -> Result<Self, String> {
        let mut file = File::open(models.join(FILE.0)).map_err(|e| e.to_string())?;
        let mut hash = Sha256::new();
        let mut buffer = vec![0; 1 << 16];
        loop {
            let n = file.read(&mut buffer).map_err(|e| e.to_string())?;
            if n == 0 {
                break;
            }
            hash.update(&buffer[..n]);
        }
        model::check_digest(FILE, &hash.finalize())?;
        Ok(Self(file))
    }

    pub fn embeddings(&self, ids: &[u32]) -> Result<Vec<f32>, String> {
        let mut out = Vec::with_capacity(ids.len() * WIDTH);
        let mut row = [0; ROW];
        for &id in ids {
            self.0
                .read_exact_at(&mut row, u64::from(id) * ROW as u64)
                .map_err(|e| e.to_string())?;
            let scale = f32::from_le_bytes([row[0], row[1], row[2], row[3]]);
            out.extend(row[4..].iter().map(|&b| f32::from(b as i8) * scale));
        }
        Ok(out)
    }
}
