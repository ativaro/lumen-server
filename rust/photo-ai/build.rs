//! Compiles dlib 20.0.1 and the shim `src/dlib.cpp` from the unpacked source archive that
//! `LUMEN_DLIB_SOURCE` names (the PyPI sdist `dlib-20.0.1.tar.gz`, SHA-256 in licenses/photos).
//! Nothing is downloaded here. -O3, SSE4.2 (the image's minimum processor), no BLAS. AVX gave the same face numbers
//! bit for bit and no speed (measured on AMD Zen 4).
use std::{env, path::PathBuf};

fn main() {
    println!("cargo:rerun-if-env-changed=LUMEN_DLIB_SOURCE");
    println!("cargo:rerun-if-changed=src/dlib.cpp");
    let source = PathBuf::from(env::var_os("LUMEN_DLIB_SOURCE").expect(
        "Set LUMEN_DLIB_SOURCE to the unpacked dlib-20.0.1 source archive (the folder with dlib/all/source.cpp)",
    ));
    let all = source.join("dlib/all/source.cpp");
    // Stored face embeddings are compared with new ones: only this dlib version computes them.
    let version = std::fs::read_to_string(source.join("dlib/CMakeLists.txt")).unwrap_or_default();
    assert!(
        all.is_file()
            && ["MAJOR \"20\"", "MINOR \"0\"", "PATCH \"1\""]
                .iter()
                .all(|part| version.contains(&format!("CPACK_PACKAGE_VERSION_{part}"))),
        "LUMEN_DLIB_SOURCE is not the unpacked dlib 20.0.1 source archive"
    );
    let mut build = cc::Build::new();
    build
        .cpp(true)
        .std("gnu++14")
        .opt_level(3)
        .warnings(false)
        .define("NDEBUG", None)
        .define("DLIB_NO_GUI_SUPPORT", None)
        .include(&source)
        .file(all)
        .file("src/dlib.cpp");
    if env::var("CARGO_CFG_TARGET_ARCH").as_deref() == Ok("x86_64") {
        build.flag("-msse4.2");
    }
    build.compile("lumen_dlib");
}
