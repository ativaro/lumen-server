//! The program as a cluster starts it. The other tests begin behind `main`.

use std::process::Command;

/// The volume is empty on the first start; the service writes its own proof of the installation there.
#[test]
fn a_cluster_starts_on_an_empty_volume() {
    let folder = std::env::temp_dir().join(format!("lumen-serve-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    let said = Command::new(env!("CARGO_BIN_EXE_lumen-updater"))
        .arg("serve")
        .arg(&folder)
        .env_clear()
        .env("KUBERNETES_SERVICE_HOST", "127.0.0.1")
        .env("LUMEN_UPDATER_TOKEN", "word")
        .env("LUMEN_UPDATER_HOLD", "127.0.0.1:0")
        .output()
        .unwrap();
    std::fs::remove_dir(&folder).unwrap();
    // Past the folder, the next thing it misses is the name of the installation.
    let said = String::from_utf8_lossy(&said.stderr);
    assert!(said.contains("LUMEN_UPDATER_NAME"), "{said}");
}
