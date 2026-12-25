use super::*;
use std::{
    os::unix::{fs::symlink, net::UnixListener},
    sync::atomic::{AtomicUsize, Ordering},
};
use zip::ZipArchive;

struct Temp(PathBuf);

impl Temp {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let path = std::env::temp_dir().join(format!(
            "lumen-zip-test-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
    fn at(&self, path: &str) -> PathBuf {
        self.0.join(path)
    }
    fn pack(&self, output: &str, names: &[&str]) -> Result<()> {
        run(
            &self.at(output),
            &names
                .iter()
                .map(|name| self.at(name).into_os_string().into_string().unwrap())
                .collect::<Vec<_>>(),
        )
    }
}
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn archives_round_trip_through_the_existing_lumen_reader() {
    let t = Temp::new();
    fs::create_dir_all(t.at("Données/leer")).unwrap();
    fs::write(t.at("Données/été.txt"), "Grüezi und hallo!").unwrap();
    fs::write(t.at("einzeln.txt"), b"\0\x01\xff").unwrap();
    t.pack("result.zip", &["einzeln.txt", "Données"]).unwrap();
    let path = t.at("result.zip");
    let mut zip = ZipArchive::new(File::open(&path).unwrap()).unwrap();
    let labels: Vec<_> = zip.file_names().map(|v| v.unwrap().into_owned()).collect();
    assert_eq!(
        labels,
        [
            "Données/",
            "Données/leer/",
            "Données/été.txt",
            "einzeln.txt"
        ]
    );
    assert!(zip.by_name("Données/leer/").unwrap().is_dir());
    assert_eq!(
        zip.by_name("Données/été.txt").unwrap().compression(),
        CompressionMethod::Deflated
    );
    let revision = super::super::stamp(&File::open(&path).unwrap()).unwrap();
    let out = t.at("out");
    let args = vec![
        "extract".into(),
        path.to_str().unwrap().into(),
        revision,
        out.to_str().unwrap().into(),
        "0".into(),
        "1".into(),
        "2".into(),
        "3".into(),
    ];
    super::super::run(&args).unwrap();
    assert_eq!(fs::read(out.join("einzeln.txt")).unwrap(), b"\0\x01\xff");
    assert_eq!(
        fs::read_to_string(out.join("Données/été.txt")).unwrap(),
        "Grüezi und hallo!"
    );
    assert!(out.join("Données/leer").is_dir());
    assert_eq!(fs::metadata(path).unwrap().mode() & 0o777, 0o600);
}

#[test]
fn no_replacement_recursion_or_duplicate_selection() {
    let t = Temp::new();
    for dir in ["a/same", "b/same"] {
        fs::create_dir_all(t.at(dir)).unwrap();
    }
    fs::write(t.at("existing"), "Keep me").unwrap();
    assert!(
        t.pack("existing", &["a"])
            .unwrap_err()
            .to_string()
            .starts_with("[zip-destination]")
    );
    assert_eq!(fs::read(t.at("existing")).unwrap(), b"Keep me");
    for (names, code) in [
        (&["a/same", "b/same"][..], "[zip-duplicate]"),
        (&["a", "a"][..], "[zip-duplicate]"),
        (&["a/same", "a"][..], "[zip-overlap]"),
    ] {
        assert!(
            t.pack("out", names)
                .unwrap_err()
                .to_string()
                .starts_with(code)
        );
        assert!(!t.at("out").exists());
    }
    assert!(
        t.pack("a/same/out", &["a"])
            .unwrap_err()
            .to_string()
            .starts_with("[zip-destination]")
    );
    assert!(!t.at("a/same/out").exists());
}

#[test]
fn refuses_links_and_special_files_at_root_in_tree_or_in_ancestors() {
    let t = Temp::new();
    fs::create_dir(t.at("source")).unwrap();
    fs::write(t.at("source/file"), "data").unwrap();
    symlink(t.at("source"), t.at("alias")).unwrap();
    symlink(t.at("source/file"), t.at("source/link")).unwrap();
    for name in ["alias", "alias/file", "source"] {
        assert!(
            t.pack("out", &[name])
                .unwrap_err()
                .to_string()
                .starts_with("[zip-special]")
        );
        assert!(!t.at("out").exists());
    }
    fs::remove_file(t.at("source/link")).unwrap();
    let directory = File::open(t.at("source")).unwrap();
    let _socket = UnixListener::bind(descriptor(&directory).join("socket")).unwrap();
    assert!(
        t.pack("out", &["source"])
            .unwrap_err()
            .to_string()
            .starts_with("[zip-special]")
    );
    assert!(!t.at("out").exists());
}

#[test]
fn rejects_unsafe_names_and_oversized_sparse_files_at_preflight() {
    let t = Temp::new();
    let big = File::create(t.at("large")).unwrap();
    big.set_len(MAX_FILE + 1).unwrap();
    assert!(
        t.pack("out", &["large"])
            .unwrap_err()
            .to_string()
            .starts_with("[zip-limit]")
    );
    fs::write(t.at("line\nbreak"), "bad").unwrap();
    assert!(
        t.pack("out", &["line\nbreak"])
            .unwrap_err()
            .to_string()
            .starts_with("[zip-name]")
    );
    assert!(!t.at("out").exists());
}

#[test]
fn detects_modified_files_added_children_and_a_replaced_ancestor() {
    let t = Temp::new();
    fs::create_dir_all(t.at("root/sub")).unwrap();
    fs::write(t.at("root/sub/file"), "before").unwrap();
    let paths = vec![t.at("root")];
    let plan = Manifest::collect(&paths, &fs::metadata(&t.0).unwrap()).unwrap();
    let file = plan
        .members
        .iter()
        .find(|m| m.name == "root/sub/file")
        .unwrap();
    let folder = plan.members.iter().find(|m| m.name == "root/sub").unwrap();
    fs::write(t.at("root/sub/file"), "after").unwrap();
    assert!(
        file.open(&paths)
            .unwrap_err()
            .to_string()
            .starts_with("[zip-changed]")
    );
    fs::write(t.at("root/sub/added"), "added").unwrap();
    assert!(
        folder
            .open(&paths)
            .unwrap_err()
            .to_string()
            .starts_with("[zip-changed]")
    );
    fs::rename(t.at("root/sub"), t.at("elsewhere")).unwrap();
    symlink(t.at("elsewhere"), t.at("root/sub")).unwrap();
    assert!(
        folder
            .open(&paths)
            .unwrap_err()
            .to_string()
            .starts_with("[zip-changed]")
    );
}

#[test]
fn real_dates_round_to_zip_precision_and_clamp_to_valid_range() {
    for (sec, expected) in [
        (i64::MIN, (1980, 1, 1)),
        (951_782_400, (2000, 2, 29)),
        (4_107_542_400, (2100, 3, 1)),
        (i64::MAX, (2107, 12, 31)),
    ] {
        let date = zip_time(sec);
        assert_eq!((date.year(), date.month(), date.day()), expected);
    }
}
