//! Embeds the ordered SQL migrations so the binary and its schema cannot drift apart.
use std::{env, fs, path::Path};

fn main() {
    let directory =
        Path::new(&env::var("CARGO_MANIFEST_DIR").unwrap()).join("../server/migrations");
    println!("cargo:rerun-if-changed={}", directory.display());
    let mut names: Vec<_> = fs::read_dir(&directory)
        .expect("server/migrations is required to build")
        .filter_map(|entry| entry.ok()?.file_name().into_string().ok())
        .filter(|name| name.ends_with(".sql"))
        .collect();
    names.sort();
    let list: String = names
        .iter()
        .map(|name| format!("({name:?}, include_str!({:?})),\n", directory.join(name)))
        .collect();
    fs::write(
        Path::new(&env::var("OUT_DIR").unwrap()).join("migrations.rs"),
        format!("&[\n{list}]"),
    )
    .unwrap();
}
