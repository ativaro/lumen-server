import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import tarfile
import pytest
import yaml

spec = importlib.util.spec_from_file_location(
    "container_release", Path(__file__).resolve().parents[1] / "deploy/container_release.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
ROLES = ("api", "web", "db", "rest", "code_runtime", "updater")


def test_package_contains_only_fixed_images_launcher_and_public_metadata(tmp_path, monkeypatch):
    # As on the machine that makes a package: its images are there, so it says what they take.
    sizes = m.download_sizes
    monkeypatch.setattr(m, "download_sizes", lambda images, root: sizes(images, root, measure=lambda image: (10, 20)))
    images = {
        name: "registry.test/lumen/" + name + "@sha256:" + "a" * 64 for name in ROLES
    }
    result = m.pack(tmp_path / "out", images, "b" * 40)
    with tarfile.open(result["archive"]) as archive:
        required = {
            "lumen-server/" + n
            for n in (
                "compose.yaml",
                "lumen",
                "README.md",
                "LICENSE",
                "THIRD_PARTY_NOTICES.md",
                "release.json",
                "images.env",
                "updates",
                "updater.image",
                "download-sizes",
                "docs/server-updates.md",
                "docs/server-recovery.md",
                "docs/storage.md",
                "licenses/SOURCE.txt",
                "licenses/SOURCE-OFFER.txt",
            )
        }
        assert required <= set(archive.getnames())
        readme = archive.extractfile("lumen-server/README.md").read().decode()
        (guide,) = re.findall(r"\[restore a server\]\(([^)]+)\)", readme)
        assert guide == "docs/server-recovery.md"
        assert b"Restore on an empty server" in archive.extractfile("lumen-server/" + guide).read()
        assert all(name in required or name.startswith(("lumen-server/licenses/updater/", "lumen-server/licenses/updater-tools/")) for name in archive.getnames())
        assert "lumen-server/licenses/updater/index.json" in archive.getnames()
        manifest = json.load(archive.extractfile("lumen-server/release.json"))
        assert manifest["images"] == images
        assert archive.getmember("lumen-server/lumen").mode == 0o755
    with pytest.raises(FileExistsError):
        m.pack(tmp_path / "out", images, "b" * 40)


def test_the_package_says_what_each_image_and_opencode_take_also_of_the_database_under_its_upstream_name():
    # The package names the copy of the database image in Lumen's registry; its maker has it as PostgreSQL publishes it.
    images = {name: "registry.test/lumen/" + name + "@sha256:" + "a" * 64 for name in ROLES}
    images["db"] = "registry.test/lumen/db@" + m.DB.split("@")[1]
    lines = m.download_sizes(images, measure=lambda image: None if image == images["db"] else (10, 20)).decode().splitlines()
    assert lines[:-1] == [images[role] + " 10 20" for role in ("api", "web", "code_runtime", "db", "rest", "updater")]
    what, unpacked, kept = lines[-1].split()
    assert what == "engine" and unpacked == kept and int(kept) > 0


def test_a_package_brings_its_update_channel_registry_and_public_key(tmp_path):
    import subprocess
    root = Path(__file__).resolve().parents[1]
    # Throwaway keys: the public key of a package is an input of its build, never part of the source.
    private = tmp_path / "release.key"
    public = tmp_path / "release.pub"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(private)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)], check=True, capture_output=True)
    images = {name: "registry.test/lumen/" + name + "@sha256:" + "a" * 64 for name in ROLES}
    channel = "https://updates.example.test/stable/release.json"
    result = m.pack(tmp_path / "out", images, "b" * 40, update_source=(channel, public))
    with tarfile.open(result["archive"]) as archive:
        source = json.load(archive.extractfile("lumen-server/update-source.json"))
        key = archive.extractfile("lumen-server/release.pub").read()
        files = json.load(archive.extractfile("lumen-server/release.json"))["files"]
    # The registry is the one of the images; the key is the given one, as the update service reads it.
    assert source == {"channel": channel, "registry": "registry.test/lumen"}
    assert key.splitlines()[1] == "".join(l for l in public.read_text().splitlines() if not l.startswith("---")).encode()
    assert files["update-source.json"] == hashlib.sha256(json.dumps(source, indent=2, sort_keys=True).encode() + b"\n").hexdigest()
    assert "release.pub" in files
    # The names are the ones the update service looks for.
    rust = (root / "updater/src/runtime.rs").read_text()
    assert f'PACKAGE_SOURCE: &str = "{m.UPDATE_SOURCE}"' in rust and f'PACKAGE_KEY: &str = "{m.UPDATE_KEY}"' in rust
    # Nothing is made from an address or key the update service would refuse.
    for number, bad in enumerate(["http://updates.example.test/r.json", "https://reader@updates.example.test/r.json",
                                  "https://updates.example.test/r.json?token=1", "https://updates.example.test/r.json#x", "updates.example.test"]):
        with pytest.raises(ValueError):
            m.pack(tmp_path / f"bad{number}", images, "b" * 40, update_source=(bad, public))
        assert not (tmp_path / f"bad{number}").exists()
    rsa = tmp_path / "rsa.pub"
    subprocess.run(["openssl", "genpkey", "-algorithm", "rsa", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(tmp_path / "rsa.key")], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(tmp_path / "rsa.key"), "-pubout", "-out", str(rsa)], check=True, capture_output=True)
    with pytest.raises(ValueError):
        m.pack(tmp_path / "bad-key", images, "b" * 40, update_source=(channel, rsa))
    # An address is never built into the launcher: it comes with the package.
    assert "http" not in (root / "deploy/container/updates").read_text()


def test_signed_package_names_its_release_and_takes_every_lumen_image_from_one_registry(tmp_path):
    import base64
    import subprocess
    key = tmp_path / "release.key"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True, capture_output=True)
    key.chmod(0o600)
    api = "registry.test/lumen/server-api@sha256:" + "a" * 64
    images = {name: "registry.test/lumen/" + name + "@sha256:" + "a" * 64 for name in ("web", "db", "code_runtime", "updater")}
    images.update(api=api, rest="registry.test/lumen/lumen-rest-server@sha256:" + "a" * 64)
    release = m.sign(images, "b" * 40, version="1.2", sequence=3, schema=1, expires=2**33, notes="n", signing_key=key)
    # One registry for all of them: neither the backup, the database nor the update service may come from somewhere else.
    for role in ("rest", "db", "updater"):
        with pytest.raises(ValueError):
            m.sign(dict(images, **{role: "other.example.test/x@sha256:" + "a" * 64}), "b" * 40, version="1.2", sequence=3,
                   schema=1, expires=2**33, notes="n", signing_key=key)
    # The release names the update service too: that is how it replaces itself.
    with pytest.raises(ValueError):
        m.sign({k: v for k, v in images.items() if k != "updater"}, "b" * 40, version="1.2", sequence=3, schema=1,
               expires=2**33, notes="n", signing_key=key)
    result = m.pack(tmp_path / "out", images, "b" * 40, release)
    with tarfile.open(result["archive"]) as archive:
        packed = archive.extractfile("lumen-server/installed-release.json").read().decode()
    assert packed == release
    payload = json.loads(base64.b64decode(json.loads(packed)["payload"]))
    assert (payload["version"], payload["sequence"], payload["images"]) == ("1.2", 3, images)


def test_bridge_contract_travels_with_the_signed_images(tmp_path):
    import base64
    key, _ = throwaway_keys(tmp_path)
    images = {r: f"registry.test/lumen/{r}@sha256:" + "b" * 64 for r in (*ROLES, "proton_mail", "proton_dav")}
    options = dict(version="2", sequence=2, schema=1, expires=2**33, notes="", signing_key=key)
    pair = {r: dict(protocol=1, storage=1, version="3.1") for r in ("proton_mail", "proton_dav")}
    signed = m.sign(images, "c" * 40, **options, bridges=pair)
    result = m.pack(tmp_path / "managed", images, "c" * 40, signed)
    with tarfile.open(result["archive"]) as archive:
        env = archive.extractfile("lumen-server/images.env").read().decode()
        assert archive.extractfile("lumen-server/docs/inbox-bridges.md").read()
        assert json.loads(archive.extractfile("lumen-server/installed-release.json").read()) == json.loads(signed)
    assert json.loads(base64.b64decode(json.loads(signed)["payload"]))["bridges"] == pair
    for role in pair:
        assert f"LUMEN_{role.upper()}_IMAGE={images[role]}" in env
    for contract in (None, {}, dict(pair, proton_dav=dict(pair["proton_dav"], protocol=2))):
        with pytest.raises(ValueError):
            m.sign(images, "c" * 40, **options, bridges=contract)
    with pytest.raises(ValueError):
        m.sign({r: v for r, v in images.items() if r != "proton_mail"}, "c" * 40, **options, bridges=pair)


def throwaway_keys(folder):
    """An Ed25519 key pair for one test: (private, public) files; never a key of a release."""
    import subprocess
    private, public = folder / "release.key", folder / "release.pub"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(private)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)], check=True, capture_output=True)
    private.chmod(0o600)
    return private, public


def source_repo(folder):
    """A git repository, committed and clean, with the files a package is made of (copies of this tree's): the tree
    a release is made from."""
    import shutil
    import subprocess
    root, repo = Path(__file__).resolve().parents[1], folder / "tree"
    names = ["deploy/container/" + n for n in ("compose.yaml", "lumen", "updates", "README.md")]
    # The installer includes the engine size as soon as any one image is available locally.
    names.append("deploy/engine/upstream.json")
    chart = root / "deploy/charts/lumen-server"
    names += [str(path.relative_to(root)) for path in chart.rglob("*") if path.is_file()]
    names += ["deploy/engine/upstream.json", "docs/server-updates.md", "docs/server-recovery.md", "docs/storage.md", "docs/inbox-bridges.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "licenses/SOURCE.txt", "licenses/SOURCE-OFFER.txt"]
    names += [str(path.relative_to(root)) for part in ("updater", "updater-tools") for path in (root / "licenses" / part).rglob("*") if path.is_file()]
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, repo / name)
    git = ["git", "-c", "user.name=test", "-c", "user.email=test@example.test", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(git + ["commit", "-q", "-m", "tree"], cwd=repo, check=True)
    return repo, subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def sign_command(folder, output, registry, **more):
    """The arguments of the signing way (the call without a command) for images in the given registry."""
    private, public = throwaway_keys(folder)
    (folder / "notes.txt").write_text("notes")
    given = dict(api="lumen-server-api", web="lumen-server-web", code_runtime="lumen-code-runtime", rest="lumen-rest-server", updater="lumen-server-updater")
    given.update(more)
    command = ["--output", str(output), "--channel", "https://updates.example.test/stable/release.json", "--public-key", str(public),
               "--version", "1.2", "--sequence", "3", "--schema", "1", "--expires", str(2**33), "--notes-file", str(folder / "notes.txt"),
               "--signing-key", str(private)]
    for role, name in given.items():
        command += ["--" + role.replace("_", "-") + "-image", f"{registry}/{name}@sha256:" + "e" * 64]
    return command


def package_files(output):
    """The files of the package archive a run left in output."""
    with tarfile.open(next(Path(output).glob("lumen-server-*.tar.gz"))) as archive:
        return {n.removeprefix("lumen-server/"): archive.extractfile(n).read() for n in archive.getnames() if archive.getmember(n).isfile()}


def read_package(output):
    """The files of the package a signing run left in output, and the images of its signed release."""
    import base64
    files = package_files(output)
    payload = json.loads(base64.b64decode(json.loads(files["installed-release.json"])["payload"]))
    return files, payload["images"]


def test_signing_packages_the_chart_with_the_same_release_and_channel(tmp_path, monkeypatch):
    import os
    import shutil
    import subprocess
    repo, head = source_repo(tmp_path)
    monkeypatch.setattr(m, "ROOT", repo)
    monkeypatch.setattr(m, "image_revision", lambda image: head)
    output = tmp_path / "out"
    m.main(sign_command(tmp_path, output, "registry.test/lumen"))
    files, images = read_package(output)
    chart = output / "lumen-server-chart.tgz"
    assert chart.is_file()
    source = repo / "deploy/charts/lumen-server"
    expected = {str(p.relative_to(source)): p.read_bytes() for p in source.rglob("*") if p.is_file()}
    expected.update({name: files[name] for name in ("release.pub", "update-source.json", "installed-release.json")})
    with tarfile.open(chart, "r:gz") as archive:
        assert {entry.name: archive.extractfile(entry).read() for entry in archive} == {
            "lumen-server/" + name: data for name, data in expected.items()}
    # Published copies of install.sh accept exactly one line: the chart must not add a second one.
    installer = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
    pattern = re.search(r"\[\[ \$line =~ (\^.*?\$) \]\]", installer).group(1).replace("\\ ", " ")
    assert re.fullmatch(pattern, (output / "SHA256SUMS").read_text().rstrip("\n"))
    helm = os.environ.get("LUMEN_HELM_BIN") or shutil.which("helm")
    if helm:
        text = subprocess.check_output([helm, "template", "trial", chart], text=True)
        assert set(re.findall(r'^\s+image: "([^"]+)"', text, re.MULTILINE)) == set(images.values())
        assert "name: trial-updater-edit" in text and "lumen-updater offer" not in text


def test_bridge_release_uses_the_normal_package_command(tmp_path, monkeypatch):
    import base64
    repo, head = source_repo(tmp_path)
    monkeypatch.setattr(m, "ROOT", repo)
    monkeypatch.setattr(m, "image_revision", lambda image: head)
    command = sign_command(tmp_path, tmp_path / "out", m.REGISTRY)
    source = tmp_path / "bridges.json"
    components = {role: dict(image=f"{m.REGISTRY}/{role}@sha256:" + "a" * 64,
                             storage=1, protocol=1, version="3.1") for role in ("proton_mail", "proton_dav")}
    source.write_text(json.dumps(components))
    m.main(command + ["--bridges-file", str(source)])
    files, signed = read_package(tmp_path / "out")
    payload = json.loads(base64.b64decode(json.loads(files["installed-release.json"])["payload"]))
    for role, item in components.items():
        assert signed[role] == item.pop("image")
        assert payload["bridges"][role] == item
    assert payload["revision"] == head


def test_the_signing_way_needs_the_backup_image_and_names_the_database_copy_of_the_registry(tmp_path, monkeypatch):
    repo, head = source_repo(tmp_path)
    monkeypatch.setattr(m, "ROOT", repo)
    command = sign_command(tmp_path, tmp_path / "out", m.REGISTRY)
    # --rest-image is a required argument, as the other images are; the fixed identifier of 19.11. is gone.
    without = command[:command.index("--rest-image")] + command[command.index("--rest-image") + 2:]
    with pytest.raises(SystemExit) as refused:
        m.main(without)
    assert refused.value.code == 2 and not (tmp_path / "out").exists()
    assert not hasattr(m, "REST") and not hasattr(m, "rest_image") and "992bb9ae" not in Path(m.__file__).read_text()
    m.main(command)
    files, signed = read_package(tmp_path / "out")
    mirror = m.REGISTRY + "/postgres:18.7-bookworm@sha256:1757c628698dd1ca67ff7a5fc386bfd91040afc62a45484c346c788b0cbe5402"
    given = {role: f"{m.REGISTRY}/{name}@sha256:" + "e" * 64 for role, name in
             dict(api="lumen-server-api", web="lumen-server-web", code_runtime="lumen-code-runtime", rest="lumen-rest-server",
                  updater="lumen-server-updater").items()}
    # The signed release, the package's list of images and images.env all name the same images, the database one the
    # copy in the registry of the others (not Docker Hub), the backup one the image of the command line.
    assert signed == dict(given, db=mirror)
    assert json.loads(files["release.json"])["images"] == signed
    assert dict(line.split("=", 1) for line in files["images.env"].decode().splitlines()) == {
        "LUMEN_" + role.upper() + "_IMAGE": image for role, image in signed.items()}
    assert all(image.startswith(m.REGISTRY + "/") for image in signed.values())
    assert files["updater.image"] == f"{m.REGISTRY}/lumen-server-updater@sha256:{'e' * 64}\n".encode()
    assert b"docker.io" not in files["images.env"] and b"=postgres:" not in files["images.env"]
    # No image of another registry gets into a release, whichever role it has, and nothing is written for it.
    for role in ("rest", "updater"):
        other = sign_command(tmp_path, tmp_path / ("other-" + role), m.REGISTRY)
        other[other.index("--" + role + "-image") + 1] = "docker.io/library/" + role + "@sha256:" + "e" * 64
        with pytest.raises(ValueError):
            m.main(other)
        assert not (tmp_path / ("other-" + role)).exists()


def revision_lines(text):
    return re.findall(r"^Revision:\s+(\S+)$", text, re.M)


def test_both_ways_make_their_package_from_the_same_export_with_the_revision_of_head(tmp_path, monkeypatch):
    import subprocess
    repo, head = source_repo(tmp_path)
    original = (repo / "licenses/SOURCE.txt").read_text()
    assert revision_lines(original) == []
    monkeypatch.setattr(m, "ROOT", repo)
    # `build` without Docker: every call of it is written down, the git calls are real.
    calls, real_run, real_output = [], subprocess.run, subprocess.check_output
    monkeypatch.setattr(m.subprocess, "run", lambda command, *a, **k: calls.append(command) if command[0] == "docker" else real_run(command, *a, **k))
    monkeypatch.setattr(m.subprocess, "check_output", lambda command, *a, **k: "sha256:" + "c" * 64 if command[:3] == ["docker", "image", "inspect"] else real_output(command, *a, **k))
    monkeypatch.setattr(m, "refuse", lambda target, deny: None)
    monkeypatch.setattr(m, "photo_state", lambda folder: Path(folder))
    private, public = throwaway_keys(tmp_path)
    m.build(tmp_path / "built", "registry.test/lumen", tmp_path, "https://updates.example.test/r.json", public, [b"x"])
    monkeypatch.setattr(m.subprocess, "run", real_run)
    monkeypatch.setattr(m.subprocess, "check_output", real_output)
    monkeypatch.setattr(m, "image_revision", lambda image: None)
    m.main(sign_command(tmp_path, tmp_path / "signed", "registry.test/lumen"))
    notices = {way: package_files(output)["licenses/SOURCE.txt"].decode() for way, output in
               (("build", tmp_path / "built/package"), ("signing", tmp_path / "signed"))}
    # Exactly one line `Revision:` in each, and it is the revision of the tree: `git rev-parse HEAD`.
    assert len(head) == 40 and all(revision_lines(text) == [head] for text in notices.values())
    assert notices["build"] == notices["signing"] == m.source_notice(original, head)[0]
    assert (tmp_path / "built/source/licenses/SOURCE.txt").read_text() == notices["build"]
    # The images of `build` carry that revision as label (the backup image of its own program does not).
    labelled = {command[command.index("-t") + 1]: f"org.opencontainers.image.revision={head}" in command for command in calls if command[1] == "build"}
    assert labelled == {f"registry.test/lumen/{name}:{head[:12]}": name != "lumen-rest-server" for name in
                        ("lumen-server-api", "lumen-code-runtime", "lumen-server-web", "lumen-rest-server", "lumen-server-updater")}
    # Every one of them names the repository, so GitHub shows the package there.
    address = m.source_notice(original, head)[1]
    assert all(f"org.opencontainers.image.source={address}" in command for command in calls if command[1] == "build")
    # The two images that would carry OpenCode are built without it, so that Lumen fetches it from its makers.
    without = {command[command.index("-t") + 1].rsplit("/", 1)[1].split(":")[0] for command in calls
               if command[1] == "build" and "LUMEN_ENGINE=fetched" in command}
    assert without == {"lumen-server-api", "lumen-code-runtime"}


def test_the_signing_way_refuses_an_unclean_tree_and_images_of_another_revision(tmp_path, monkeypatch, capsys):
    import subprocess
    repo, head = source_repo(tmp_path)
    monkeypatch.setattr(m, "ROOT", repo)
    labels, asked = {}, []

    def label(image):
        asked.append(image)
        return labels.get(image.split("/")[-1].split("@")[0])

    monkeypatch.setattr(m, "image_revision", label)
    # A file that is not committed, and a changed one: nothing is signed or written.
    (repo / "stray.txt").write_text("x")
    with pytest.raises(SystemExit, match="Commit"):
        m.main(sign_command(tmp_path, tmp_path / "unclean", "registry.test/lumen"))
    (repo / "stray.txt").unlink()
    (repo / "LICENSE").write_text("changed")
    with pytest.raises(SystemExit, match="Commit"):
        m.main(sign_command(tmp_path, tmp_path / "unclean", "registry.test/lumen"))
    subprocess.run(["git", "checkout", "-q", "LICENSE"], cwd=repo, check=True)
    assert not (tmp_path / "unclean").exists()
    # An image built from another revision stops the signing; the names say which one.
    labels.update({"lumen-server-web": "f" * 40, "lumen-server-api": head})
    with pytest.raises(SystemExit, match="web image was built from revision " + "f" * 40):
        m.main(sign_command(tmp_path, tmp_path / "other", "registry.test/lumen"))
    assert not (tmp_path / "other").exists()
    # The same revision, or images that are not here (no label), pass; the unchecked ones are named.
    labels.update({"lumen-server-web": head})
    asked.clear()
    capsys.readouterr()
    m.main(sign_command(tmp_path, tmp_path / "ok", "registry.test/lumen"))
    # The images of Lumen are asked, not the backup and database images (they carry no label of `build`).
    assert sorted(asked) == sorted(f"registry.test/lumen/{n}@sha256:" + "e" * 64 for n in ("lumen-server-api", "lumen-server-web", "lumen-code-runtime", "lumen-server-updater"))
    error = capsys.readouterr().err
    assert "not checked" in error and "without label): code_runtime, updater\n" in error


def test_the_label_of_a_local_image_is_found_by_its_digest():
    import shutil
    import subprocess
    import tempfile
    import uuid
    if not shutil.which("docker") or subprocess.run(["docker", "version"], capture_output=True).returncode:
        pytest.skip("no docker")
    tags = ["lumen-label-test:" + uuid.uuid4().hex[:12] for _ in range(2)]
    try:
        for tag, lines in zip(tags, ("LABEL org.opencontainers.image.revision=" + "a" * 40 + "\n", "")):
            with tempfile.TemporaryDirectory() as folder:
                subprocess.run(["docker", "build", "--provenance=false", "-q", "-t", tag, "-f", "-", folder], input=("FROM scratch\n" + lines).encode(), check=True, capture_output=True)
        ids = [subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", tag], text=True).strip() for tag in tags]
        # Whatever the image is called in the release, the digest finds it here.
        assert [m.image_revision("registry.test/anything@" + digest) for digest in ids] == ["a" * 40, None]
        assert m.image_revision("registry.test/anything@sha256:" + "0" * 64) is None
        assert m.image_revision("-x@sha256:bad") is None
    finally:
        subprocess.run(["docker", "rmi", *tags], capture_output=True)


def test_the_database_image_is_a_copy_in_the_registry_of_the_other_images(tmp_path, monkeypatch):
    import re
    root = Path(__file__).resolve().parents[1]
    # One registry per package: the database image is no longer downloaded from Docker Hub.
    assert m.db_image("registry.test/lumen") == "registry.test/lumen/" + m.DB
    assert m.db_image(m.REGISTRY).startswith(m.REGISTRY + "/postgres:") and m.db_image(m.REGISTRY).endswith(m.DB.split("@")[1])
    assert re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.:_-]*/[a-zA-Z0-9][a-zA-Z0-9._-]*", m.REGISTRY)
    # The self-build pulls the very same upstream image.
    assert "db=" + m.DB + "\n" in (root / "deploy/container/lumen").read_text()
    # The build takes the registry from the one constant unless the operator names another one.
    seen = []
    monkeypatch.setattr(m, "build", lambda *args: seen.append(args))
    (tmp_path / "deny").write_text("example.test\n")
    command = ["build", "--output", "o", "--photo-models", "p", "--channel", "https://updates.example.test/r.json",
               "--public-key", "k", "--deny", str(tmp_path / "deny")]
    m.tool(command)
    m.tool(command + ["--registry", "registry.test/lumen"])
    assert [args[1] for args in seen] == [m.REGISTRY, "registry.test/lumen"]
    # The package of the older way, from images that are already published, names the same copy.
    images = {name: "registry.test/lumen/" + name + "@sha256:" + "a" * 64 for name in ("api", "web", "code_runtime")}
    images.update(db=m.db_image("registry.test/lumen"), rest="registry.test/lumen/lumen-rest-server@sha256:" + "a" * 64,
                  updater="registry.test/lumen/updater@sha256:" + "a" * 64)
    result = m.pack(tmp_path / "out", images, "b" * 40)
    with tarfile.open(result["archive"]) as archive:
        env = archive.extractfile("lumen-server/images.env").read().decode().splitlines()
    assert all(line.split("=", 1)[1].startswith("registry.test/lumen/") for line in env), env


def tar_bytes(files, compression=""):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:" + compression) as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


def test_publication_check_reads_every_layer_nested_archive_and_the_build_history(tmp_path):
    deny = [b"build.example.internal"]
    below = tar_bytes({
        "usr/share/doc/source.tar.gz": tar_bytes({"project-1/AGENTS.md": b"x", "project-1/.claude/a": b"x"}, "gz"),
        "app/notes.txt": b"see BUILD.example.internal/page",
        "usr/local/bin/opencode": b"Co-Authored-By: x\n at build.example.internal",
        "usr/bin/gpg": b"This file was generated with care",
        "app/broken.gz": b"\x1f\x8b\x08\x00 not really",
        "root/tasks/plan.md": b"x",
        "app/build.example.internal-\udcff": b"",
    }, "gz")
    # The layer above deletes a file; the layer below still hands it out and is read.
    above = tar_bytes({"app/.wh.notes.txt": b"", "srv/page.js": b"/* Generated with [Claude Code] */"})
    history = json.dumps({"history": [{"created_by": "RUN fetch https://build.example.internal/x"}]}).encode()
    image = tmp_path / "image.tar"
    image.write_bytes(tar_bytes({"blobs/sha256/low": below, "blobs/sha256/top": above, "blobs/sha256/cfg": history}))
    hits = m.check(image, deny)
    low = "blobs/sha256/low!"
    assert hits == sorted([
        low + "usr/share/doc/source.tar.gz!project-1/AGENTS.md: agent file",
        low + "usr/share/doc/source.tar.gz!project-1/.claude/a: agent folder",
        low + "app/notes.txt: build.example.internal",
        # OpenCode is not passed on: no published image holds it, in no layer.
        low + "usr/local/bin/opencode: OpenCode, which is not passed on",
        low + "usr/local/bin/opencode: build.example.internal",
        low + "usr/local/bin/opencode: co-authored-by:",
        low + "app/broken.gz: unreadable",
        low + "root/tasks/plan.md: agent folder",
        low + "app/build.example.internal-\udcff: build.example.internal",
        "blobs/sha256/top!srv/page.js: generated with [claude",
        "blobs/sha256/cfg: build.example.internal",
    ])

    clean = tmp_path / "clean.tar"
    clean.write_bytes(tar_bytes({"blobs/sha256/low": tar_bytes({"app/run": b"OpenCode and Anthropic are named"}, "gz")}))
    assert m.check(clean, deny) == []
    folder = tmp_path / "folder"
    (folder / ".codex").mkdir(parents=True)
    (folder / "install.sh").write_text("curl https://build.example.internal/\n")
    assert m.check(folder, deny) == [".codex: agent folder", "install.sh: build.example.internal"]


def test_publication_check_needs_a_deny_list_that_names_something(tmp_path):
    path = tmp_path / "deny.txt"
    path.write_text("# only a comment\n")
    with pytest.raises(ValueError):
        m.deny_list(path)
    path.write_text("Host.Internal\n")
    assert m.deny_list(path)[0] == b"host.internal"


def test_a_build_stamps_its_revision_under_the_one_source_address_of_the_notice():
    text = (Path(__file__).resolve().parents[1] / "licenses/SOURCE.txt").read_text()
    stamped, address = m.source_notice(text, "a" * 40)
    assert address.startswith("https://") and f"Source:    {address}\nRevision:  {'a' * 40}\n" in stamped
    assert stamped.replace(f"Revision:  {'a' * 40}\n", "") == text
    with pytest.raises(ValueError):
        m.source_notice("Source:    not an address\n", "a" * 40)


def test_published_images_take_exactly_the_fixed_photo_models(tmp_path):
    root, state = tmp_path / "source", tmp_path / "state"
    (root / "deploy").mkdir(parents=True)
    (state / "opt/photo-models").mkdir(parents=True)
    model = state / "opt/photo-models/siglip2-vision.onnx"
    model.write_bytes(b"weights")
    (root / m.PHOTO_PINS).write_text(hashlib.sha256(b"weights").hexdigest() + "  opt/photo-models/siglip2-vision.onnx\n")
    assert m.photo_state(state, root) == state
    (state / "opt/photo-models/extra").write_bytes(b"x")
    with pytest.raises(ValueError):
        m.photo_state(state, root)
    (state / "opt/photo-models/extra").unlink()
    model.write_bytes(b"other weights")
    with pytest.raises(ValueError):
        m.photo_state(state, root)


@pytest.mark.parametrize(
    "value",
    [
        "image:latest",
        "image@sha256:bad",
        "image@sha256:" + "a" * 64 + "\nBAD=x",
        "bad$(id)@sha256:" + "a" * 64,
    ],
)
def test_mutable_or_injected_images_are_rejected_without_output(tmp_path, value):
    images = {name: "registry.test/" + name + "@sha256:" + "a" * 64 for name in ROLES}
    images["api"] = value
    with pytest.raises(ValueError):
        m.pack(tmp_path / "out", images, "b" * 40)
    assert not (tmp_path / "out").exists()


def test_native_backend_package_resolves_with_private_shared_scratch(tmp_path,monkeypatch):
    import os
    import subprocess
    # The .env that `lumen-backend container-install prepare` derives (its own unit tests cover the writer).
    values={'LUMEN_DB_PASSWORD':'a'*64,'LUMEN_SECRET_KEY':'b'*64,'LUMEN_SETUP_TOKEN':'c'*64,'LUMEN_ORIGIN':'https://localhost:18449',
            'LUMEN_PORT':'18449','LUMEN_BIND':'127.0.0.1','LUMEN_TLS':'internal','LUMEN_INSTALL_ROOT':str(tmp_path),
            'COMPOSE_PROJECT_NAME':'native-package','LUMEN_GUIDED_SETUP':'1','LUMEN_PROXY_SUBNET':'172.20.7.0/29',
            'LUMEN_PRIVATE_SUBNET':'172.20.7.8/29','LUMEN_OUTSIDE_SUBNET':'172.20.7.16/29','LUMEN_PROXY_WEB':'172.20.7.2','LUMEN_PROXY_API':'172.20.7.3'}
    (tmp_path/'.env').write_text(''.join(k+'='+json.dumps(v)+'\n' for k,v in values.items()))
    env={**os.environ,**{'LUMEN_'+kind+'_IMAGE':'registry.test/'+kind.lower()+'@sha256:'+'a'*64 for kind in ('API','WEB','DB','REST','CODE_RUNTIME')}}
    root=Path(__file__).resolve().parents[1]
    def resolved():
        return json.loads(subprocess.check_output([
            "docker", "compose", "--env-file", str(tmp_path / ".env"),
            "-f", str(root / "deploy/container/compose.yaml"), "config", "--format", "json",
        ], env=env, text=True))

    config=resolved();services=config['services'];native=services['api']
    assert set(services)=={'db','api','code-runtime','worker','rest','web'}
    for name in ("api", "worker"):
        assert not services[name].get("cpus")
        # One engine per worker place (at most 32), each with some 17 threads where all cores are open.
        assert int(services[name]["pids_limit"]) >= 4 * 32 * 17
    # Only the worker names a weight, below the 1024 that stands for "none". Older runc turns 1024 itself
    # into less than an unnamed container has, which would put the database behind every other one.
    for name in ("api", "db"):
        assert not services[name].get("cpu_shares")
    assert services["worker"]["cpu_shares"] < 1024
    for memory in ("2g", "4g", "8g", "32g"):
        env["LUMEN_WORKER_DEFAULT"] = memory
        assert int(resolved()["services"]["worker"]["mem_limit"]) == int(memory[:-1]) << 30
    with (tmp_path/".env").open("a") as settings:
        settings.write("LUMEN_WORKER_MEMORY=7g\nLUMEN_API_MEMORY=3g\n")
    custom = resolved()["services"]
    assert int(custom["worker"]["mem_limit"]) == 7 << 30
    assert int(custom["api"]["mem_limit"]) == 3 << 30
    assert not native.get('ports')
    assert native['read_only'] and native['cap_drop']==['ALL']
    # The program runs in a loop of its container, so a crash keeps the network of worker and code-runtime.
    assert native['command'][:2]==['/bin/sh','-c'] and '/usr/local/bin/lumen-backend api & ' in native['command'][2]
    assert native['environment']['LUMEN_RUST_LISTEN']=='0.0.0.0:8090'
    assert native['healthcheck']['test']==['CMD','/usr/local/bin/lumen-backend','probe','http://127.0.0.1:8090/readyz','--status','204']
    mounts=[]
    for name in ('api','worker'):
        service=services[name]
        assert service['image']==native['image']
        assert service['environment']['LUMEN_VAULT_CONNECTOR_URL']=='http://127.0.0.1:8090'
        assert service['environment']['LUMEN_COMPOSE_SCRATCH']=='/compose-scratch'
        mounts.append(next(v for v in service['volumes'] if v['target']=='/compose-scratch')['source'])
    assert len(set(mounts))==1
    volume=config['volumes'][mounts[0]]
    assert volume['driver_opts']['type']=='tmpfs'
    for name in ('worker','code-runtime'):
        assert services[name]['network_mode']=='service:api'
    assert services['web']['depends_on']['api']['condition']=='service_healthy'
    # worker: the native worker owns clock and queues; its health reads the clock heartbeat.
    assert services['worker']['command']==['/usr/local/bin/lumen-backend','worker']
    assert services['worker']['healthcheck']['test']==['CMD','/usr/local/bin/lumen-backend','worker','--health']
    # auth: the native owner trusts X-Forwarded-For only from Caddy's fixed proxy address.
    assert native['environment']['FORWARDED_ALLOW_IPS']==services['web']['networks']['proxy']['ipv4_address']


def test_the_api_image_brings_the_settings_an_update_installs():
    import re
    root = Path(__file__).resolve().parents[1]
    final = (root / "deploy/Dockerfile").read_text().rsplit("\nFROM ", 1)[1]
    assert "\nCOPY deploy/container/compose.yaml /app/compose.yaml\n" in final
    assert '"/app/compose.yaml"' in (root / "updater/src/runtime.rs").read_text()
    # The API answers only after every migration: its health check must not give up before the update service does.
    runtime = (root / "updater/src/runtime.rs").read_text()
    switch = runtime.split("async fn validate(", 1)[1].split("async fn reopen(", 1)[0]
    waits = [int(seconds) for seconds in re.findall(r'"--wait-timeout",\s*"(\d+)"', switch)]
    api = yaml.safe_load((root / "deploy/container/compose.yaml").read_text())["services"]["api"]
    assert waits and int(api["healthcheck"].get("start_period", "0s").removesuffix("s")) >= max(waits)
    # The one source: the update service has no copy of its own; only its tests read the file while it is built.
    assert "compose.yaml" not in (root / "deploy/Dockerfile.updater").read_text().rsplit("\nFROM ", 1)[1]
    # The update service derives no `.env` values: a variable a later version adds needs a default.
    # What `container-install prepare` writes into every `.env`, and the images of images.env.
    installed = {"DB_PASSWORD", "SECRET_KEY", "SETUP_TOKEN", "ORIGIN", "PORT", "BIND", "TLS", "INSTALL_ROOT",
                 "GUIDED_SETUP", "PROXY_SUBNET", "PRIVATE_SUBNET", "OUTSIDE_SUBNET", "PROXY_WEB", "PROXY_API",
                 "API_IMAGE", "WEB_IMAGE", "CODE_RUNTIME_IMAGE", "DB_IMAGE", "REST_IMAGE"}
    text = (root / "deploy/container/compose.yaml").read_text()
    required = set(re.findall(r"(?<!\$)\$\{([A-Z0-9_]+)(?:\}|:?\?)", text))
    assert required <= {"COMPOSE_PROJECT_NAME", *("LUMEN_" + name for name in installed)}, required


# vault2: native storage administration (method, path) for the release operator.
STORAGE_ADMIN = [('GET','/api/storage'),('POST','/api/storage/targets'),('GET','/api/storage/targets/{id}'),
                 ('PUT','/api/storage/targets/{id}'),('POST','/api/storage/targets/{id}/check'),
                 ('PUT','/api/storage/targets/{id}/credentials'),('PUT','/api/storage/targets/{id}/limits'),
                 ('PUT','/api/storage/targets/{id}/encryption'),('PUT','/api/storage/classes/data'),
                 ('GET','/api/storage/encryption-pending'),('POST','/api/storage/encrypt/{id}')]


@pytest.mark.skipif(not __import__('os').getenv('LUMEN_CADDY_TEST_IMAGE'),reason='Explicit pinned gateway image required')
@pytest.mark.parametrize("group", ["projects", "conversations", "inbox-read", "contacts-tasks", "code-library", "backups-admin", "assistant-tools", "vault", "identity", "audio", "devices", "drive-photos", "devices2"])
def test_native_routes_reach_gateway(tmp_path, group):
    import re
    import subprocess
    import threading
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    from uuid import uuid4
    import httpx
    from caddy_gateway import start
    root=Path(__file__).resolve().parents[1]
    # R24: Python registers nothing; the groups below list the retired routes that must reach the native owner.
    routes=[]
    if group=='inbox-read':
        # inbox-calendar: every retired Python Inbox/Calendar handler, the Inbox chat included, goes native.
        assert routes==[],routes
        retired={
            'GET':'''/api/inbox/chat /api/inbox/chat/tools /api/calendar/accounts /api/calendar/accounts/{identity}/calendars /api/calendar/accounts/{identity}/events /api/calendar/accounts/{identity}/settings /api/calendar/local /api/calendar/local/{identity}/events /api/calendar/local/{identity}/events/{event_id} /api/calendar/local/{identity}/shares /api/calendar/local/{identity}/trash /api/calendar/overview /api/calendar/proposals /api/calendar/view/{identity}/events /api/calendar/view/{identity}/events/{event_id} /api/inbox/accounts /api/inbox/accounts/{identity}/folders /api/inbox/accounts/{identity}/messages /api/inbox/accounts/{identity}/messages/{uid} /api/inbox/accounts/{identity}/messages/{uid}/attachments/{part} /api/inbox/accounts/{identity}/search /api/inbox/accounts/{identity}/settings /api/inbox/accounts/{identity}/sync /api/inbox/contacts /api/inbox/contacts/discovered /api/inbox/contacts/{identity:uuid} /api/inbox/destinations /api/inbox/drafts /api/inbox/drafts/{identity} /api/inbox/drafts/{identity}/attachments/{attachment_id} /api/inbox/drive /api/inbox/drive/{file_id}/link /api/inbox/labels /api/inbox/message-actions/{identity} /api/inbox/messages/{identity} /api/inbox/messages/{identity}/analyses /api/inbox/messages/{identity}/compose /api/inbox/messages/{identity}/images/{index} /api/inbox/messages/{identity}/reference /api/inbox/messages/{identity}/thread /api/inbox/oauth/callback/{provider} /api/inbox/oauth/flows/{identity} /api/inbox/oauth/launch/{ticket} /api/inbox/oauth/providers /api/inbox/oauth/ready /api/inbox/oauth/returned /api/inbox/organized /api/inbox/preferences /api/inbox/preferences/calendar /api/inbox/projects /api/inbox/recipients /api/inbox/targets /api/inbox/tasks /api/inbox/tasks/{identity} /api/inbox/tasks/{identity}/content''',
            'POST':'''/api/inbox/chat /api/inbox/chat/{identity}/save /api/inbox/chat/{identity}/undo /api/calendar/accounts /api/calendar/accounts/{identity}/check /api/calendar/accounts/{identity}/sync /api/calendar/availability /api/calendar/invitations/preview /api/calendar/local /api/calendar/local/{identity}/events /api/calendar/local/{identity}/events/{event_id}/invitation /api/calendar/local/{identity}/events/{event_id}/restore /api/calendar/local/{identity}/events/{event_id}/undo /api/calendar/local/{identity}/invitations /api/calendar/local/{identity}/membership /api/calendar/local/{identity}/shares /api/calendar/proposals/{identity}/approve /api/calendar/proposals/{identity}/decline /api/calendar/search /api/calendar/view/{identity}/proposals /api/inbox/accounts /api/inbox/accounts/{identity}/check /api/inbox/accounts/{identity}/sync /api/inbox/contacts /api/inbox/contacts/{identity}/restore /api/inbox/drafts /api/inbox/drafts/{identity}/approve /api/inbox/drafts/{identity}/attachments/{attachment_id} /api/inbox/drafts/{identity}/cancel /api/inbox/drafts/{identity}/decline /api/inbox/drafts/{identity}/drive-attachments/{file_id} /api/inbox/drafts/{identity}/restore /api/inbox/drafts/{identity}/source-attachments/{part} /api/inbox/messages/actions /api/inbox/messages/{identity}/analyses /api/inbox/messages/{identity}/attachments/{part}/copy /api/inbox/messages/{identity}/handoff /api/inbox/oauth/flows/{identity}/cancel /api/inbox/oauth/flows/{identity}/confirm /api/inbox/oauth/{provider}/start /api/inbox/targets /api/inbox/tasks''',
            'PUT':'''/api/calendar/local/{identity} /api/calendar/local/{identity}/events/{event_id} /api/calendar/local/{identity}/shares/{grant_id} /api/inbox/contacts/{identity} /api/inbox/drafts/{identity} /api/inbox/preferences /api/inbox/tasks/{identity}''',
            'PATCH':'''/api/calendar/accounts/{identity}/settings /api/calendar/local/{identity}/events/{event_id}/occurrence /api/inbox/accounts/{identity}/settings /api/inbox/messages/{identity} /api/inbox/preferences/calendar /api/inbox/tasks/{identity}''',
            'DELETE':'''/api/calendar/accounts/{identity} /api/calendar/local/{identity}/events/{event_id} /api/calendar/local/{identity}/shares/{grant_id} /api/inbox/accounts/{identity} /api/inbox/contacts/{identity} /api/inbox/drafts/{identity}/attachments/{attachment_id} /api/inbox/targets/{identity}''',
        }
        routes=[(method,path) for method,paths in retired.items() for path in paths.split()]
        assert len(routes)==117
    elif group=='contacts-tasks':
        assert routes==[]  # inbox-calendar: contacts and Inbox tasks are part of the retired list above.
        routes=[('POST','/api/inbox/tasks/{identity}/automation')]  # Python handler retired in R20.
        # inbox-calendar end
    elif group=='vault':
        # vault: R22 native owner (one-use consent execution: vault2).
        routes=[('GET','/bridge/vault'),('POST','/bridge/vault/{id}'),('DELETE','/bridge/vault/{id}'),('GET','/bridge/vault/{id}/content'),
                ('GET','/api/vault/personal/versions'),('POST','/api/vault/personal/versions/{id}'),('DELETE','/api/vault/personal/versions/{id}'),
                ('GET','/api/vault/personal/versions/{id}/content'),('GET','/api/vault/shared'),('POST','/api/vault/shared'),
                ('GET','/api/vault/shared/{id}/members'),('POST','/api/vault/shared/{id}/members'),('GET','/api/vault/shared/{id}/versions'),
                ('POST','/api/vault/shared/{id}/versions/{v}'),('DELETE','/api/vault/shared/{id}/versions/{v}'),
                ('GET','/api/vault/shared/{id}/versions/{v}/content'),('GET','/api/vault/unlock-requests'),('POST','/api/vault/unlock-requests'),
                ('GET','/api/vault/unlock-requests/{id}'),('POST','/api/vault/unlock-requests/{id}/approve'),('POST','/api/vault/unlock-requests/{id}/consume'),
                ('POST','/api/vault/unlock-requests/{id}/decline'),('POST','/api/vault/unlock-requests/{id}/cancel'),('GET','/api/vault/storage'),
                ('GET','/api/vault/storage/migration'),('POST','/api/vault/storage/migrate/personal/{id}'),('GET','/api/vault/assistant/catalogue'),
                ('PUT','/api/vault/assistant/catalogue'),('DELETE','/api/vault/assistant/catalogue'),('GET','/api/vault/assistant/requests'),
                ('GET','/api/vault/assistant/requests/{id}'),('POST','/api/vault/assistant/requests/{id}/decline')]
    elif group=='devices':
        # devices: native registry, lifecycle, paired self-service; desktop app sessions belong to identity; pairing stays on Python.
        routes=[('GET','/api/devices'),('PUT','/api/devices/{id}/permissions'),('GET','/api/devices/{id}/data-access'),
                ('PUT','/api/devices/{id}/data-access'),('GET','/api/device-groups'),('PUT','/api/device-groups/{id}'),
                ('DELETE','/api/device-groups/{id}'),('DELETE','/api/devices/{id}'),('GET','/api/devices/{id}/disconnection'),
                ('POST','/api/devices/{id}/backup-disposition'),
                ('GET','/bridge/me'),('GET','/bridge/sync'),('POST','/bridge/sync-complete'),('POST','/bridge/ack'),
                ('POST','/bridge/backup-complete'),('GET','/bridge/connection'),('POST','/bridge/inventory'),
                ('POST','/bridge/system-access'),('GET','/bridge/disconnect'),('POST','/bridge/disconnect')]
    elif group=='devices2':
        # devices2: desktop requests, Wake-on-LAN, delegated management, schedules and task/file artifacts.
        routes=[('GET','/api/desktop-actions'),('GET','/api/desktop-actions/{id}'),('POST','/api/desktop-actions/{id}/dismiss'),
                ('GET','/bridge/actions'),('GET','/bridge/actions/{id}'),('POST','/bridge/actions/{id}'),
                ('POST','/bridge/actions/{id}/progress'),('POST','/api/devices/{id}/launch'),('POST','/api/device-diagnostics'),
                ('GET','/api/device-diagnostics/{id}'),('PUT','/api/devices/{id}/wake'),('DELETE','/api/devices/{id}/wake'),
                ('POST','/api/devices/{id}/wake'),('GET','/api/devices/{id}/managers'),('PUT','/api/devices/{id}/managers'),
                ('DELETE','/api/devices/{id}/managers/{g}'),('GET','/api/managed-devices'),('POST','/api/device-management'),
                ('GET','/api/device-management/{id}'),('GET','/bridge/management'),('POST','/bridge/management'),
                ('GET','/bridge/management/{id}'),('GET','/bridge/management/{id}/wake'),('POST','/bridge/management/{id}/wake'),
                ('GET','/api/device-schedules'),('PUT','/api/device-schedules/{id}'),('DELETE','/api/device-schedules/{id}'),
                ('GET','/bridge/artifacts/{id}')]
    elif group=='code-library':
        # R20a native owner; later Code stages and the runtime stream stay on Python.
        routes=[('GET','/api/code-library'),('GET','/api/code-library/capabilities'),('GET','/api/code-library/{id}'),
                ('GET','/api/code-library/{id}/template'),('GET','/api/code-library/{id}/versions'),('GET','/api/code-library/{id}/versions/{v}'),
                ('POST','/api/code-library/clock-preview'),('POST','/api/code-library/service-inputs/{id}'),
                ('DELETE','/api/code-library/service-inputs/{id}/events'),('POST','/api/code-library/service-events/{id}'),
                ('POST','/api/code-library/creation-plan'),('GET','/api/code-library/creation-plan/{id}'),('POST','/api/code-library/{id}/tool-test'),
                ('POST','/api/code-library/{id}/runs'),
                # R20b block runs, previews and drafts.
                ('POST','/api/code-library/block-proposal'),('GET','/api/code-library/block-proposal/{id}'),
                ('POST','/api/code-library/{id}/block-proposal'),('GET','/api/code-library/{id}/block-proposal/{task}'),
                ('POST','/api/code-library/{id}/block-preview'),('GET','/api/code-library/{id}/block-runs'),
                ('POST','/api/code-library/{id}/block-runs'),('POST','/api/code-library/{id}/block-runs/{run}'),
                # code-content: content catalogue and metadata preview, retired note/reader residuals.
                ('GET','/api/code-library/content/catalog'),('POST','/api/code-library/content/preview'),
                ('GET','/api/files/{id}/marks'),('POST','/api/files/{id}/marks'),('DELETE','/api/files/{id}/marks/{m}'),
                ('GET','/api/notes/trash'),('GET','/api/notes/{id}/versions'),('GET','/api/notes/{id}/versions/{r}'),
                ('POST','/api/notes/{id}/restore'),('POST','/api/notes/{id}/checklist'),
                # code-content: retired Python note, document index/export and Compose PDF handlers (R10/R11 release paths).
                ('GET','/api/documents'),('POST','/api/documents'),('GET','/api/documents/{id}'),('PATCH','/api/documents/{id}'),
                ('DELETE','/api/documents/{id}'),('GET','/api/documents/{id}/export'),('GET','/api/documents/{id}/connections'),
                ('GET','/api/note-collections'),('POST','/api/note-collections'),('PATCH','/api/note-collections'),('DELETE','/api/note-collections'),
                ('GET','/api/note-templates'),('POST','/api/note-drafts/tags'),('POST','/api/note-drafts/template'),('POST','/api/notes/daily'),
                ('GET','/bridge/notes'),('GET','/bridge/notes/{id}'),('POST','/bridge/notes/{id}'),('GET','/bridge/notes/assets/{c}'),
                ('POST','/bridge/notes/assets/{c}'),('GET','/bridge/note-collections'),('POST','/bridge/note-collections'),
                ('GET','/api/drive/documents/status'),('PUT','/api/drive/documents/settings'),('POST','/api/drive/documents/retry'),
                ('GET','/api/drive/documents/search'),('GET','/api/drive/documents/{id}/content'),('POST','/api/drive/documents/export'),
                ('GET','/api/translate/pdf'),('POST','/api/translate/pdf'),('GET','/api/translate/pdf/{id}'),('GET','/api/translate/pdf/{id}/{part}'),
                ('POST','/api/translate/pdf/{id}/cancel'),('POST','/api/translate'),
                # code-content: retired Python memory preference, sync, search and source handlers.
                ('GET','/api/memory/preferences'),('PUT','/api/memory/preferences'),('GET','/api/memory/review'),
                ('POST','/api/memory/permissions'),('GET','/api/memory/search'),
                ('GET','/api/memory/search-status'),('GET','/bridge/memories'),
                ('GET','/bridge/memories/context'),('POST','/bridge/memories/context/validate'),('GET','/bridge/memories/{id}'),
                ('POST','/bridge/memories/{id}'),('GET','/api/tasks/{id}/sources'),
                # code-content: retired Python knowledge permission, proposal and persona handlers.
                ('GET','/api/knowledge-permissions'),('PUT','/api/knowledge-permissions'),('GET','/bridge/knowledge-context'),
                ('POST','/bridge/knowledge-context/validate'),('GET','/api/tasks/{id}/proposals'),('POST','/api/tasks/{id}/proposals'),
                ('POST','/api/proposals/{id}/approve'),('POST','/api/proposals/{id}/undo'),('DELETE','/api/proposals/{id}'),
                ('GET','/api/persona'),('PUT','/api/persona'),
                # code-content: native account UI preferences and extension inventory.
                ('GET','/api/sync-preferences'),('PUT','/api/sync-preferences'),('GET','/bridge/sync-preferences'),
                ('POST','/bridge/sync-preferences'),('GET','/api/engine/extensions'),
                # R20b block triggers; their clock is the native routine timer.
                ('GET','/api/code-library/{id}/block-trigger'),('PATCH','/api/code-library/{id}/block-trigger'),
                # code-events: event catalogue, source pickers and event test.
                ('GET','/api/code-library/event-catalog'),('GET','/api/code-library/event-sources'),('POST','/api/code-library/{id}/event-test'),
                # code-preview: preview tickets, the paired desktop preview and confirmed results.
                ('POST','/api/code-library/{id}/runtime/preview'),('GET','/bridge/code-library/{id}/preview/'),
                ('GET','/bridge/code-library/{id}/preview/src/main.js'),('POST','/bridge/code-library/{id}/preview/api'),
                ('PUT','/bridge/code-library/{id}/preview/api'),('DELETE','/bridge/code-library/{id}/preview/api'),
                ('GET','/api/code-library/{id}/runtime/targets'),('GET','/bridge/code-library/{id}/runtime/targets'),
                ('POST','/api/code-library/{id}/runtime/result'),('POST','/api/code-library/{id}/runtime/app-result'),
                ('POST','/bridge/code-library/{id}/runtime/app-result')]
        # code-runtime: native project runtime operations for sessions and paired devices.
        routes += [(method,prefix+'/code-library/{id}/runtime/'+tail) for prefix in ('/api','/bridge') for method,tail in
                   [('GET','info'),('GET','execution'),('GET','turns'),('GET','parallel'),('POST','create'),('POST','cancel-git'),
                    ('POST','open'),('POST','mode'),('POST','git'),('POST','execution'),('POST','execution/check'),
                    ('POST','apply'),('POST','merge-fork'),('POST','turns/stop'),('GET','file'),('PUT','file'),('GET','tree'),
                    ('POST','jobs'),('GET','jobs/{job}'),('DELETE','jobs/{job}'),('GET','engine/session'),('POST','engine/session'),
                    ('GET','engine/session/ses_a/events'),('POST','engine/permission/{p}/reply'),('PATCH','patch'),('GET','export'),
                    ('GET','execution/{x}'),('GET','evidence/{x}'),('POST','runs'),('GET','block-runs')]]
        routes += [('POST','/bridge/code-library/{id}/runtime/import')]
        routes += [(method,'/bridge/code-library/{id}/preview/'+tail) for method in ('GET','POST','PUT','DELETE') for tail in ('','src/main.js')]
        routes += [('GET','/bridge/code-library/{id}/runtime/preview/index.html'),('POST','/bridge/code-library/{id}/runtime/preview')]
        # integ: neighbours of the native Code result/preview routes no longer fall back to Python; Rust answers 404/405.
        routes += [('POST','/api/code-library/{id}/runtime/targets'),('GET','/api/code-library/{id}/runtime/result'),
                   ('POST','/bridge/code-library/{id}/runtime/result'),('POST','/api/code-library/{id}/runtime/app-result/x'),
                   ('GET','/api/code-library/{id}/runtime/preview')]
        # code-writes: R20a write paths.
        routes+=[('POST','/api/code-library'),('POST','/api/code-library/import'),('POST','/api/code-library/from-task/{id}'),('PUT','/api/code-library/{id}')]
    elif group=='drive-photos':
        # drive-photos: Python Drive, Files and Photos handlers retired; the gateway sends these to the native owner.
        routes=[tuple(item.split(' ')) for item in [
                'DELETE /api/drive/shares/{kind}/{identity}/{share}','DELETE /api/drive/uploads/{key}',
                'DELETE /api/photos/albums/{identity}','DELETE /bridge/drive/uploads/{key}','GET /api/drive/browse',
                'GET /api/drive/inventory','GET /api/drive/shares/{kind}/{identity}','GET /api/drive/uploads/{key}',
                'GET /api/file-destinations','GET /api/file-folders','GET /api/files','GET /api/files-storage','GET /api/files/{identity}',
                'GET /api/files/{identity}/access','GET /api/files/{identity}/activity','GET /api/files/{identity}/content',
                'GET /api/files/{identity}/versions','GET /api/photos','GET /api/photos/albums','GET /api/photos/albums/{identity}',
                'GET /api/photos/collections','GET /api/photos/comparisons','GET /api/photos/discover','GET /api/photos/discover/people',
                'GET /api/photos/discover/photo/{identity}','GET /api/photos/duplicates','GET /api/photos/editing',
                'GET /api/photos/formats','GET /api/photos/imports','GET /api/photos/imports/{identity}','GET /api/photos/locked',
                'GET /api/photos/locked/assets','GET /api/photos/locked/assets/{identity}/content',
                'GET /api/photos/locked/assets/{identity}/header','GET /api/photos/places','GET /api/photos/series',
                'GET /api/photos/settings','GET /api/photos/text-recognition','GET /api/photos/thumbnails','GET /api/photos/timeline',
                'GET /api/photos/{identity}','GET /api/photos/{identity}/labels','GET /api/photos/{identity}/similar',
                'GET /api/photos/{identity}/text','GET /api/photos/{identity}/variants','GET /api/photos/{identity}/{kind}',
                'GET /bridge/drive/changes','GET /bridge/drive/files/{identity}/content','GET /bridge/drive/inventory',
                'GET /bridge/drive/search','GET /bridge/drive/uploads/{key}','PATCH /api/file-folders/{identity}',
                'PATCH /api/files/{identity}','PATCH /api/photos/albums/{identity}','PATCH /api/photos/discover/faces/{identity}',
                'PATCH /api/photos/discover/people/{identity}','PATCH /api/photos/locked','PATCH /api/photos/locked/assets/{identity}',
                'POST /api/drive/shares/{kind}/{identity}','POST /api/drive/trash','POST /api/drive/uploads/{key}/finish','POST /api/drive/uploads/{request_id}',
                'POST /api/file-folders','POST /api/files','POST /api/files/{identity}/copy','POST /api/files/{identity}/restore',
                'POST /api/files/{identity}/save','POST /api/photos/albums','POST /api/photos/comparisons',
                'POST /api/photos/discover/analyze/{identity}','POST /api/photos/discover/people/{identity}/merge',
                'POST /api/photos/imports','POST /api/photos/imports/{identity}/start','POST /api/photos/locked',
                'POST /api/photos/locked/assets/{identity}/move-in','POST /api/photos/locked/assets/{identity}/move-out',
                'POST /api/photos/organize','POST /api/photos/text/{task_id}/note','POST /api/photos/{identity}/prepare',
                'POST /api/photos/{identity}/process','POST /api/photos/{identity}/text','POST /api/photos/{identity}/variants',
                'POST /bridge/drive/changes','POST /bridge/drive/documents/read','POST /bridge/drive/files/{identity}','POST /bridge/drive/folders',
                'POST /bridge/drive/folders/{identity}','POST /bridge/drive/upload','POST /bridge/drive/uploads/{key}/finish',
                'POST /bridge/drive/uploads/{request_id}','PUT /api/drive/uploads/{key}','PUT /api/files/{identity}/favorite',
                'PUT /api/photos/albums/{identity}/items','PUT /api/photos/discover/faces/{identity}/visibility',
                'PUT /api/photos/discover/photo/{identity}/categories','PUT /api/photos/locked/assets/{identity}',
                'PUT /api/photos/locked/deposit','PUT /api/photos/settings','PUT /api/photos/{identity}/labels',
                'PUT /bridge/drive/uploads/{key}']]
        assert len(routes)==100
    # backups-admin: R22 native owner; the Python handlers are retired.
    elif group=='backups-admin':
        routes=[('GET','/api/backups/devices'),('GET','/api/backups/catalogue'),('GET','/api/backups/overview'),
                ('GET','/api/backups/recovery'),('DELETE','/api/backups/recovery/{id}'),('GET','/api/backups/{id}/usage'),
                ('GET','/api/backups/{id}/retention-preview'),('POST','/api/backups/{id}/snapshots/{s}/mark'),
                ('POST','/api/backups/{id}/recovery'),('POST','/bridge/backup-catalogue'),('POST','/bridge/backup-status'),
                ('GET','/bridge/backup-targets'),('POST','/bridge/backup-recovery/{id}/catalogue'),
                ('POST','/bridge/backup-recovery/{id}/status'),('GET','/backup/{id}/config'),('POST','/backup/{id}/'),
                ('DELETE','/backup/{id}/locks/{l}'),('GET','/api/system'),('GET','/api/installation'),('PUT','/api/installation')]
    # end backups-admin
    elif group=='assistant-tools':
        # assistant-tools: R20f native skill catalogue and task tool evidence.
        routes=[('GET','/api/skills/index.json'),('GET','/api/skills/{name}/SKILL.md'),('GET','/api/tasks/{id}/tools'),('GET','/api/assistant/tools')]
    elif group=='identity':
        # auth: R23 session lifecycle, pairing, desktop app sessions and second factor; devices stay on Python.
        routes=[('GET',p) for p in ['/api/status','/api/health','/api/me','/api/people','/api/mobile/catalog','/api/auth/mobile/sessions',
                                     '/api/auth/mobile/{id}','/api/device-pairings/{id}','/api/security']]
        routes+=[('POST',p) for p in ['/api/auth/setup','/api/auth/login','/api/auth/accept','/api/auth/logout','/api/people/invitations',
                                      '/api/people/{id}/disable','/api/auth/mobile','/api/auth/mobile/password','/api/auth/mobile/revocation',
                                      '/api/auth/mobile/revoke','/api/auth/mobile/enrol','/api/auth/mobile/claim','/api/auth/mobile/exchange',
                                      '/api/auth/mobile/renew','/api/auth/mobile/{id}/approve','/api/device-pairings',
                                      '/bridge/pairings/preview','/bridge/pairings/approve','/bridge/pairings/decline',
                                      '/api/auth/recover','/api/auth/desktop/exchange','/api/security/totp/start',
                                      '/api/security/totp/activate','/bridge/apps/session-ticket','/bridge/apps/session-renew']]
        routes+=[('PUT','/api/auth/mobile/renewal'),('DELETE','/api/auth/mobile/sessions/{id}'),('DELETE','/api/auth/mobile/{id}'),
                 ('DELETE','/api/device-pairings/{id}')]
    # audio: R21 native Audio owner; the remaining Audio routes stay on Python.
    elif group=='audio':
        routes=[('GET','/api/speech/status'),('GET','/api/voice/status'),
                ('POST','/api/media/transcribe'),('POST','/api/media/script'),('POST','/api/media/speak'),
                ('GET','/api/media/processing'),('GET','/api/media/library'),('GET','/api/media/tasks'),
                ('GET','/api/media/sources/{id}'),('POST','/api/media/recordings'),
                ('GET','/api/media/recordings/{id}'),('GET','/api/media/recordings/{id}/content'),
                ('GET','/api/media/records'),('POST','/api/media/records'),('GET','/api/media/records/{id}'),
                ('PUT','/api/media/records/{id}'),('PATCH','/api/media/records/{id}/archive'),
                ('DELETE','/api/media/records/{id}')]
    # audio: end.
    else:
        if group=='projects':
            # Retired Python registrations no longer appear in the inventory; the gateway still owns them.
            routes += [(m,'/api/project-collections/{project_id}/tasks'+p) for m,p in [('GET',''),('POST',''),('GET','/actions'),
                       ('GET','/{identity}'),('PUT','/{identity}'),('PATCH','/{identity}/archive'),('PUT','/{identity}/reminder'),
                       ('POST','/{identity}/action'),('GET','/{identity}/action'),('GET','/{identity}/action/preview'),('POST','/{identity}/action/advance')]]
            routes += [('POST','/api/project-collections/{project_id}/source-preview')]  # code-content: Python handler retired.
            # code-content: retired Python project, project sync and source handlers.
            routes += [(m,'/api/project-collections'+p) for m,p in [('GET',''),('POST',''),('GET','/resources/search'),
                       ('GET','/{id}'),('PUT','/{id}'),('POST','/{id}/links'),('DELETE','/{id}/links'),('GET','/{id}/members'),('PUT','/{id}/members'),
                       ('DELETE','/{id}/members/{m}'),('POST','/{id}/capture'),('GET','/{id}/question-sources'),('POST','/{id}/questions'),
                       ('POST','/{id}/web-links'),('GET','/{id}/conversations/{t}/file-updates'),('POST','/{id}/conversations/{t}/file-updates')]]
            routes += [(m,'/bridge/project-collections'+p) for m,p in [('GET',''),('POST',''),('GET','/resources/search'),('GET','/{id}'),('PUT','/{id}'),
                       ('POST','/{id}/links'),('DELETE','/{id}/links'),('GET','/{id}/question-sources'),('POST','/{id}/questions')]]
            routes += [(m,'/bridge/projects'+p) for m,p in [('GET',''),('GET','/{p}'),('POST','/{p}'),('GET','/{p}/activity'),('POST','/{p}/links'),
                       ('POST','/{p}/items'),('POST','/{p}/items/{i}'),('POST','/{p}/items/{i}/archive'),
                       ('POST','/{p}/tasks/{i}/cancel'),('POST','/{p}/tasks/{i}/rerun')]]
            routes += [(m,'/api/projects/{p}'+p) for m,p in [('GET',''),('POST','/items'),('PUT','/items/{i}'),('PATCH','/items/{i}/archive')]]
            routes += [('GET','/api/source-options'),('GET','/api/sources'),('POST','/api/sources'),('DELETE','/api/sources/{i}'),
                       ('GET','/api/sources/{i}/browse'),('GET','/api/sources/{i}/content')]
        if group=='conversations':  # code-content: retired Python conversation residuals.
            routes += [('GET','/api/notifications/count'),('GET','/api/events'),('GET','/api/events/stream'),('GET','/api/mobile/events/stream'),('GET','/api/desktop/events/stream'),('GET','/api/provider'),
                       ('POST','/api/provider'),('GET','/api/provider/models'),('POST','/api/provider/models'),('POST','/api/provider/setup'),
                       ('GET','/bridge/models'),('POST','/bridge/context-files/{id}'),('POST','/bridge/context/capability'),
                       ('GET','/api/context/sources'),('GET','/api/context/folders/{id}/sources'),('POST','/api/context/capability'),
                       ('POST','/api/context/preview')]
        if group=='conversations':
            # devices2: retired Python registrations of paired tasks and handoffs stay native at the gateway.
            routes += [('GET','/bridge/conversations'),('GET','/bridge/tasks/{id}'),('GET','/bridge/tasks/{id}/history'),
                       ('POST','/bridge/tasks/{id}/complete'),('POST','/bridge/tasks/{id}/cancel'),('GET','/bridge/tasks/{id}/handoff'),
                       ('POST','/bridge/tasks/{id}/claim'),('POST','/bridge/tasks/{id}/lease'),('POST','/bridge/tasks/{id}/paused'),
                       ('POST','/api/tasks/{id}/handoff'),('GET','/api/tasks/{id}/handoffs'),('POST','/api/tasks/{id}/pause')]
        # audio: the two retired Python image setup handlers are appended below.
        assert len(routes)>=(57 if group=='projects' else 27 if group=='conversations' else 35)
    if group=='inbox-read':
        routes += [('GET','/api/inbox/rules'),('GET','/api/inbox/rules/{id}'),('POST','/api/inbox/rules'),('GET','/api/inbox/rule-templates'),
                   ('GET','/api/inbox/task-templates'),('POST','/api/inbox/task-automations')]  # Python handlers retired in R20.
    if group=='conversations':
        routes += [('POST','/api/devices/{id}/open-artifact'),('POST','/bridge/tasks'),('GET','/bridge/task-receipts/{id}'),('PUT','/api/provider/vision'),('POST','/api/provider/vision/models')]
    servers=[]
    for label in ('native','python'):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200);self.send_header('X-Upstream',self.server.marker.decode());self.end_headers()
                if self.command!='HEAD':self.wfile.write(self.server.marker)
            do_POST=do_PUT=do_PATCH=do_DELETE=do_HEAD=do_GET
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.marker=label.encode();servers.append(server)
        threading.Thread(target=server.serve_forever,daemon=True).start()
    # The packaged gateway as the web starter fills it in for a local HTTP origin (the port is the one of caddy_gateway.start).
    cfg=((root/'deploy/Caddyfile').read_text().replace(' {$LUMEN_WEB_TLS}\n','').replace('{$LUMEN_PROXY_SCHEME}','http')
         .replace('{$LUMEN_API_UPSTREAM:lumen-proxy-api:8090}','lumen-proxy-api:8090'))
    # R24: no gateway rule reaches the retired Python API any more; previews and the API both go native.
    assert 'lumen-proxy-api:8000' not in cfg and cfg.count('reverse_proxy lumen-proxy-api:8090')==2 and cfg.count('reverse_proxy')==3  # the third: LiveKit
    for server,old in zip(servers,('lumen-proxy-api:8090','lumen-proxy-api:8000')):
        cfg=cfg.replace(old,'127.0.0.1:'+str(server.server_port))
    name='lumen-r12-gateway-'+uuid4().hex[:10]
    try:
        with (tmp_path/'gateway.log').open('wb') as log:
            number=start(name,lambda port:cfg.replace('{$LUMEN_WEB_ADDRESS}',f'http://127.0.0.1:{port}'),log)
            with httpx.Client(base_url=f'http://127.0.0.1:{number}',trust_env=False,timeout=3) as client:
                for method,path in routes:
                    path=re.sub(r'\{[^}]+\}',str(uuid4()),path)
                    assert client.request(method,path).text=='native',(method,path)
                for method,path,expected in [('GET','/api/services/mcp','native'),('POST','/api/services/mcp','native'),('POST','/api/internal/source-proposal','native'),('POST','/api/services/mcp/'+str(uuid4())+'/oauth','native'),('GET','/api/status','native'),('POST','/api/security','native'),('GET','/api/security/totp/start','native'),('GET','/bridge/apps/session-ticket','native'),('GET','/api/devices','native'),('GET','/bridge/me','native'),('GET','/api/tasks/'+str(uuid4())+'/proposals','native'),('GET','/api/tasks/'+str(uuid4())+'/tools','native'),('POST','/api/inbox/targets','native'),('POST','/api/inbox/chat','native'),('GET','/api/inbox/chat/tools','native'),('GET','/api/inbox/contacts','native'),('POST','/api/inbox/drafts','native')]:
                    assert client.request(method,path).text==expected,(method,path)
                # code-targets: operator build targets (R20c).
                for method,path in [('GET','/api/code-build-targets'),('POST','/api/code-build-targets'),
                                    ('DELETE','/api/code-build-targets/build-'+'1'*24),('POST','/api/code-build-targets/build-'+'1'*24+'/check'),
                                    ('PUT','/api/services/mcp/{id}/projects'),('PUT','/api/services/mcp/{id}/code'),('PUT','/api/services/mcp/{id}/routines')]:
                    path=re.sub(r'\{[^}]+\}',str(uuid4()),path)
                    assert client.request(method,path).text=='native',(method,path)
                if group=='assistant-tools':
                    # HEAD on the skill and tool catalogues gets the native 405, as it did from Python.
                    for path in ['/api/skills/index.json','/api/skills/x/SKILL.md','/api/tasks/'+str(uuid4())+'/tools','/api/assistant/tools']:
                        assert client.head(path).headers['x-upstream']=='native',path
                if group=='vault':  # vault2: one-use consent execution and storage administration are native as well.
                    assert client.post('/api/vault/assistant/requests/'+str(uuid4())+'/approve').text=='native'
                    for method,path in STORAGE_ADMIN:
                        assert client.request(method,path.replace('{id}',str(uuid4()))).text=='native',(method,path)
                # mcp: household records
                for method,path in [('GET','/api/household'),('PUT','/api/household/'+str(uuid4()))]:
                    assert client.request(method,path).text=='native',(method,path)
                # end mcp
                # audio: setup and dictation are native; a path outside the Audio contract gets the native owner's refusal.
                if group=='audio':
                    for method,path in [('POST','/api/speech/setup'),('POST','/api/voice/setup'),('POST','/api/speech/dictate')]:
                        assert client.request(method,path).text=='native',(method,path)
                    for method,path in [('GET','/api/media/recordings'),('GET','/api/media/records/a/b/c'),
                                        ('POST','/api/media/processing'),('GET','/api/media/sources/a/b')]:
                        assert client.request(method,path).text=='native',(method,path)
                # audio: end.
                if group=='devices':  # devices: direct pairing is native too.
                    assert client.request('POST','/api/devices').text=='native'
                if group=='devices2':  # devices2: neighbouring paths and methods get the native owner's refusal.
                    for method,path in [('GET','/api/devices/{id}/launch'),('POST','/api/devices/{id}/managers'),
                                        ('GET','/bridge/artifacts/{id}/x'),('PATCH','/api/device-schedules/{id}')]:
                        path=re.sub(r'\{[^}]+\}',str(uuid4()),path)
                        assert client.request(method,path).text=='native',(method,path)
                if group=='drive-photos':
                    # The retired binding and Mobile upload migrations reach the native owner, which has no such route.
                    for method,path in [('GET','/bridge/drive/migrations/{id}'),('POST','/bridge/drive/migrations/{id}'),
                                        ('DELETE','/bridge/drive/migrations/{id}'),('POST','/bridge/drive/migrations/preview'),
                                        ('POST','/bridge/drive/migrations/uploads/{id}/resume'),('POST','/api/drive/uploads/{id}/review'),
                                        ('POST','/api/drive/uploads/{id}/adopt')]:
                        path=re.sub(r'\{[^}]+\}',str(uuid4()),path)
                        assert client.request(method,path).text=='native',(method,path)
                if group=='code-library':
                    # code-runtime: every project runtime route is native.
                    for method,path in [('POST','/api/code-library/{id}/runtime/turns'),('POST','/bridge/code-library/{id}/runtime/turns'),
                                        ('GET','/api/code-library/{id}/runtime/models'),('GET','/bridge/code-library/{id}/runtime/models'),
                                        ('GET','/api/code-library/{id}/runtime/turns'),
                                        ('POST','/api/code-library/{id}/runtime/fork'),('POST','/bridge/code-library/{id}/runtime/fork'),
                                        ('POST','/api/code-library/{id}/runtime/app-snapshot'),('POST','/api/code-library/{id}/runtime/publish'),
                                        ('POST','/api/code-library/{id}/runtime/launch'),('POST','/bridge/code-library/{id}/runtime/launch')]:
                        path=re.sub(r'\{[^}]+\}',str(uuid4()),path)
                        assert client.request(method,path).text=='native',(method,path)
                if group=='identity':
                    # auth: without trusted_proxies Caddy replaces client-supplied X-Forwarded-For with the client address.
                    seen=[]
                    class Forwarded(servers[0].RequestHandlerClass):
                        def do_POST(self):
                            seen.append(self.headers.get_all('X-Forwarded-For'))
                            super().do_POST()
                    servers[0].RequestHandlerClass=Forwarded
                    spoofed=[('X-Forwarded-For','203.0.113.9'),('X-Forwarded-For','198.51.100.1, 203.0.113.10')]
                    assert client.post('/api/auth/login',headers=spoofed).text=='native'
                    assert seen==[['127.0.0.1']]
    finally:
        subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=False,timeout=15)
        for server in servers:server.shutdown();server.server_close()


def test_the_source_offer_names_its_address_and_comes_with_every_image():
    root = Path(__file__).resolve().parents[1]
    offer = (root / "licenses/SOURCE-OFFER.txt").read_text()
    assert re.search(r"^Source packages:\s+[a-z0-9-]+(\.[a-z0-9-]+)+/\S+\s*$", offer, re.M), "no address set"
    assert offer.isascii() and not re.search(r"/home/|@", offer)
    for name in ("deploy/Dockerfile", "deploy/Dockerfile.code-runtime", "deploy/Dockerfile.web"):
        assert re.search(r"^COPY licenses ", (root / name).read_text(), re.M), name
    for name in ("deploy/Dockerfile.updater", "deploy/rest-server/Dockerfile"):
        assert re.search(r"^COPY .*licenses/SOURCE-OFFER\.txt", (root / name).read_text(), re.M), name


DEBIAN_ROWS = (
    "libc6 glibc 2.36-9+deb12u10 1\nlibc-bin glibc 2.36-9+deb12u10 1\nlibc-dev-bin glibc 2.36-9+deb12u10 0\n"
    "libjpeg62-turbo libjpeg-turbo 1:2.1.5-2 0\nzlib1g zlib 1:1.2.13.dfsg-1 1\n"
)


def test_the_binary_packages_of_one_source_package_make_one_line_in_packages_txt():
    assert m.source_packages("debian", DEBIAN_ROWS) == ["glibc=2.36-9+deb12u10", "zlib=1:1.2.13.dfsg-1"]
    alpine = (
        "P:busybox\nV:1.37.0-r31\no:busybox\nc:abc\nL:GPL-2.0-only\nF:bin\nR:busybox\n\n"
        "P:busybox-binsh\nV:1.37.0-r31\no:busybox\nc:abc\nL:GPL-2.0-only\n\n"
        "P:zlib\nV:1.3.1-r2\no:zlib\nc:def\nL:Zlib\n"
    )
    assert m.source_packages("alpine", alpine) == ["busybox=1.37.0-r31 abc"]


def fake_set(monkeypatch, images):
    """Images that list their packages and a fetch that finds every package except those named gone."""
    fetched = []

    def fetch(image, family, lines, folder):
        fetched.append((image, list(lines)))
        folder.mkdir(parents=True, exist_ok=True)
        for line in lines:
            (folder / (line.split("=")[0] + ".dsc")).write_text(line)
        return {line for line in lines if line.startswith("gone=")}, 1000

    monkeypatch.setattr(m, "list_in_image", lambda image: images[image])
    monkeypatch.setattr(m, "fetch_in_image", fetch)
    return fetched


def test_a_source_package_that_is_gone_is_named_missing_and_fails_the_run(tmp_path, monkeypatch):
    images = {
        "registry.test/a:1": ("debian", DEBIAN_ROWS + "gone gone 1.0-1 1\n"),
        "registry.test/b:1": ("debian", "libc6 glibc 2.36-9+deb12u10 1\nmake make-dfsg 4.3-4.1 1\n"),
    }
    fetched = fake_set(monkeypatch, images)
    with pytest.raises(SystemExit) as failed:
        m.sources(tmp_path / "set", list(images))
    assert failed.value.code not in (0, None)
    assert (tmp_path / "set/a_1/packages.txt").read_text() == "glibc=2.36-9+deb12u10\ngone=1.0-1 MISSING\nzlib=1:1.2.13.dfsg-1\n"
    assert (tmp_path / "set/b_1/packages.txt").read_text() == "glibc=2.36-9+deb12u10\nmake-dfsg=4.3-4.1\n"
    # One pool per family: what both images hold is fetched once.
    assert fetched[1] == ("registry.test/b:1", ["make-dfsg=4.3-4.1"])
    listed = [line.split("  ")[1] for line in (tmp_path / "set/SHA256SUMS").read_text().splitlines()]
    assert listed == sorted(listed) and "debian/glibc.dsc" in listed and "a_1/packages.txt" in listed
    with pytest.raises(SystemExit, match="missing"):  # an incomplete set never becomes an image
        m.sources_image(tmp_path / "set", "registry.test/sources:x")


def test_a_complete_set_is_checked_against_its_sums_before_it_becomes_an_image(tmp_path, monkeypatch):
    fake_set(monkeypatch, {"registry.test/a:1": ("debian", DEBIAN_ROWS)})
    m.sources(tmp_path / "set", ["registry.test/a:1"])
    m.check_set(tmp_path / "set")
    (tmp_path / "set/debian/glibc.dsc").write_text("changed")
    with pytest.raises(SystemExit, match="SHA256SUMS"):
        m.check_set(tmp_path / "set")


def test_the_set_image_takes_several_tags_for_the_one_image(tmp_path, monkeypatch):
    fake_set(monkeypatch, {"registry.test/a:1": ("debian", DEBIAN_ROWS)})
    m.sources(tmp_path / "set", ["registry.test/a:1"])
    builds = []
    monkeypatch.setattr(m.subprocess, "run", lambda command, **k: builds.append(command))
    m.tool(["sources-image", "--output", str(tmp_path / "set"), "--tag", "ghcr.io/example/sources:0123456789ab", "--tag", "ghcr.io/example/sources:latest"])
    (command,) = builds
    assert [command[n + 1] for n, word in enumerate(command) if word == "-t"] == ["ghcr.io/example/sources:0123456789ab", "ghcr.io/example/sources:latest"]
    assert command[command.index("--label") + 1] == "org.opencontainers.image.source=https://github.com/ativaro/lumen-server"
    with pytest.raises(SystemExit):  # without a name there is nothing to push
        m.tool(["sources-image", "--output", str(tmp_path / "set")])


def test_the_files_of_a_set_are_grouped_into_layers_by_path_without_cutting_a_file():
    mb = 10**6
    sizes = {"debian/c.tar": 500 * mb, "SHA256SUMS": 1000, "debian/a.dsc": 300 * mb, "debian/b.dsc": 300 * mb, "debian/d.tar": 100 * mb,
             "alpine/x/APKBUILD": 5000, "alpine/x/src.tar": 90 * mb}
    groups = m.layer_groups(sizes)
    # In the order of the paths, a layer ends where the next file would pass the limit, and a file above the limit is alone.
    assert groups == [["SHA256SUMS", "alpine/x/APKBUILD", "alpine/x/src.tar", "debian/a.dsc"], ["debian/b.dsc"], ["debian/c.tar"], ["debian/d.tar"]]
    assert m.layer_groups(dict(reversed(list(sizes.items())))) == groups
    assert all(sum(sizes[path] for path in group) <= m.LAYER_BYTES or len(group) == 1 for group in groups)
    assert sorted(path for group in groups for path in group) == sorted(sizes)
    # A set of the size of a release (about 3 GB in 500 files, one source package of 0.9 GB) stays a handful of layers.
    release = {f"debian/package-{number:03d}.tar.xz": 5 * mb for number in range(500)}
    release["debian/fonts-noto.tar.xz"] = 900 * mb
    release["SHA256SUMS"] = 50_000
    layers = m.layer_groups(release)
    assert len(layers) <= 12 and all(sum(release[path] for path in group) <= m.LAYER_BYTES or len(group) == 1 for group in layers)
    # What would need more layers than a registry takes is refused, not cut differently.
    with pytest.raises(SystemExit, match="more than 60"):
        m.layer_groups({f"file-{number}": m.LAYER_BYTES for number in range(61)})
    assert len(m.layer_groups({f"file-{number}": m.LAYER_BYTES for number in range(60)})) == 60


@pytest.mark.parametrize("limit, layers", [(m.LAYER_BYTES, 1), (25, 4)])
def test_the_set_image_gives_back_exactly_the_files_of_the_set(tmp_path, monkeypatch, limit, layers):
    import shutil
    import subprocess
    import uuid
    if not shutil.which("docker") or subprocess.run(["docker", "version"], capture_output=True).returncode:
        pytest.skip("no docker")
    monkeypatch.setattr(m, "LAYER_BYTES", limit)
    fake_set(monkeypatch, {"registry.test/a:1": ("debian", DEBIAN_ROWS)})
    m.sources(tmp_path / "set", ["registry.test/a:1"])
    tag = "lumen-sources-test:" + uuid.uuid4().hex[:12]
    container = "lumen-sources-test-" + uuid.uuid4().hex[:12]
    try:
        m.sources_image(tmp_path / "set", tag)
        subprocess.run(["docker", "create", "--name", container, tag, "/none"], check=True, capture_output=True)
        sums = (tmp_path / "set/SHA256SUMS").read_text()
        (tmp_path / "back").mkdir()
        for line in ["SHA256SUMS"] + [row.split("  ")[1] for row in sums.splitlines()]:
            (tmp_path / "back" / line).parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["docker", "cp", f"{container}:/{line}", str(tmp_path / "back" / line)], check=True, capture_output=True)
        assert (tmp_path / "back/SHA256SUMS").read_text() == sums and m.checksums(tmp_path / "back") == sums
        # One layer per group, the set itself unchanged and no build context left beside it.
        files = {path.relative_to(tmp_path / "set").as_posix(): path.stat().st_size for path in (tmp_path / "set").rglob("*") if path.is_file()}
        found = subprocess.check_output(["docker", "image", "inspect", "--format", "{{len .RootFS.Layers}}", tag], text=True)
        assert int(found) == len(m.layer_groups(files)) == layers
        m.check_set(tmp_path / "set")
        assert list(tmp_path.glob(".layers-*")) == []
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        subprocess.run(["docker", "rmi", tag], capture_output=True)
