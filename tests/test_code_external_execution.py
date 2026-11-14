"""File integrity and the external execution boundary, without a local workload."""

import io
import json
import os
import subprocess
import tarfile
import time
from types import SimpleNamespace
from uuid import uuid4
import pytest

from server import code_transfer as transfer


def archive(root):
    output = io.BytesIO()
    manifest = transfer.snapshot(root, output)
    output.seek(0)
    return output, manifest


def test_round_trip_binary_executable_empty_folder_and_link(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "empty").mkdir()
    (source / "bin").mkdir()
    (source / "bin" / "run").write_bytes(bytes(range(256)) * 64)
    (source / "bin" / "run").chmod(0o755)
    (source / "alias").symlink_to("bin/run")
    stream, manifest = archive(source)
    result = tmp_path / "result"
    result.mkdir()
    transfer.unpack(stream, result)
    assert archive(result)[1] == manifest
    assert (result / "empty").is_dir()
    assert (result / "alias").read_bytes() == bytes(range(256)) * 64


@pytest.mark.parametrize(
    "name,kind,target",
    [
        ("../escape", "file", ""),
        ("/escape", "file", ""),
        ("alias", "symlink", "/etc"),
        ("alias", "symlink", "../../outside"),
        ("alias", "hardlink", "file"),
    ],
)
def test_untrusted_tar_cannot_escape_or_link_host_files(tmp_path, name, kind, target):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as output:
        info = tarfile.TarInfo(name)
        if kind == "symlink":
            info.type = tarfile.SYMTYPE
            info.linkname = target
        if kind == "hardlink":
            info.type = tarfile.LNKTYPE
            info.linkname = target
        output.addfile(info)
    stream.seek(0)
    with pytest.raises(ValueError):
        transfer.unpack(stream, tmp_path)


def test_result_preserves_concurrent_edits_and_returns_new_files_and_deletions(tmp_path):
    source = tmp_path / "working"
    source.mkdir()
    (source / "edit.txt").write_text("before")
    (source / "deleted.txt").write_text("remove")
    stream, before = archive(source)
    result = tmp_path / "result"
    result.mkdir()
    transfer.unpack(stream, result)
    (result / "edit.txt").write_text("remote")
    (result / "created.bin").write_bytes(b"\0binary")
    (result / "deleted.txt").unlink()
    after = archive(result)[1]
    (source / "edit.txt").write_text("local concurrent edit")
    assert transfer.receive(source, result, before, after, "job") == ["edit.txt"]
    assert (source / "edit.txt").read_text() == "local concurrent edit"
    assert (source / ".lumen-results/job/edit.txt").read_text() == "remote"
    assert (source / "created.bin").read_bytes() == b"\0binary"
    assert not (source / "deleted.txt").exists()


def test_returned_empty_directories_are_preserved(tmp_path):
    source=tmp_path/'working';source.mkdir()
    stream,before=archive(source)
    result=tmp_path/'result';result.mkdir();transfer.unpack(stream,result)
    (result/'new'/'empty').mkdir(parents=True)
    assert transfer.receive(source,result,before,archive(result)[1],'empty')==[]
    assert (source/'new'/'empty').is_dir()


def test_directory_deletion_preserves_new_local_children(tmp_path):
    source=tmp_path/'working';(source/'old').mkdir(parents=True)
    (source/'old'/'remove').write_text('unchanged')
    stream,before=archive(source)
    result=tmp_path/'result';result.mkdir();transfer.unpack(stream,result)
    (result/'old'/'remove').unlink();(result/'old').rmdir()
    (source/'old'/'keep').write_text('new local work')
    assert transfer.receive(source,result,before,archive(result)[1],'directory')==['old']
    assert (source/'old'/'keep').read_text()=='new local work'


def test_file_and_directory_type_changes_round_trip(tmp_path):
    source=tmp_path/'working';source.mkdir();(source/'entry').write_text('before')
    stream,before=archive(source)
    result=tmp_path/'result';result.mkdir();transfer.unpack(stream,result)
    (result/'entry').unlink();(result/'entry'/'empty').mkdir(parents=True)
    after=archive(result)[1]
    assert transfer.receive(source,result,before,after,'directory')==[]
    assert (source/'entry'/'empty').is_dir()
    (result/'entry'/'empty').rmdir();(result/'entry').rmdir();(result/'entry').write_text('after')
    assert transfer.receive(source,result,after,archive(result)[1],'file')==[]
    assert (source/'entry').read_text()=='after'


def test_new_directory_conflicting_with_local_file_keeps_both(tmp_path):
    source=tmp_path/'working';source.mkdir();stream,before=archive(source)
    result=tmp_path/'result';result.mkdir();transfer.unpack(stream,result)
    (result/'entry').mkdir();(result/'entry'/'file').write_text('remote')
    (source/'entry').write_text('local')
    conflicts=transfer.receive(source,result,before,archive(result)[1],'conflict')
    assert set(conflicts)=={'entry','entry/file'}
    assert (source/'entry').read_text()=='local'
    assert (source/'.lumen-results/conflict/entry/file').read_text()=='remote'


def project(tmp_path, monkeypatch):
    owner = str(uuid4())
    root = tmp_path / owner / str(uuid4())
    (root / "working").mkdir(parents=True)
    (root / ".execution.json").write_text(json.dumps({"target": "builder"}))
    config = tmp_path / "targets.json"
    config.write_text(
        json.dumps(
            {
                "builder": dict(
                    title="Test builder",
                    owners=[owner],
                    host="builder",
                    config=str(tmp_path / "ssh.conf"),
                    root=str(tmp_path / "remote"),
                )
            }
        )
    )
    monkeypatch.setenv("LUMEN_CODE_SSH_TARGETS", str(config))
    return SimpleNamespace(root=root, working=root / "working")


@pytest.fixture
def ssh_target(tmp_path, monkeypatch):
    """An actual loopback sshd; all keys, files and commands are synthetic."""
    import getpass
    import socket

    repo = project(tmp_path, monkeypatch)
    key = tmp_path / "identity"
    host = tmp_path / "host"
    for path in (key, host):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server_config = tmp_path / "sshd.conf"
    server_config.write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {host}\nPidFile {tmp_path}/sshd.pid\nAuthorizedKeysFile {key}.pub\nStrictModes no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\nUsePAM no\nLogLevel ERROR\n"
    )
    log = (tmp_path / "sshd.log").open("w+")
    daemon = subprocess.Popen(["/usr/bin/sshd", "-D", "-e", "-f", str(server_config)], stderr=log)
    known = tmp_path / "known_hosts"
    known.write_text(f"[127.0.0.1]:{port} " + host.with_suffix(".pub").read_text())
    (tmp_path / "ssh.conf").write_text(
        f"Host builder\n HostName 127.0.0.1\n Port {port}\n User {getpass.getuser()}\n IdentityFile {key}\n IdentitiesOnly yes\n UserKnownHostsFile {known}\n"
    )
    remote = tmp_path / "remote"
    remote.mkdir(mode=0o700)
    deadline = time.monotonic() + 5
    try:
        while time.monotonic() < deadline:
            if daemon.poll() is not None:
                log.seek(0)
                pytest.fail(log.read())
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.05)
        yield repo
    finally:
        daemon.terminate()
        daemon.wait(timeout=5)
        log.close()


def shell(repo, command, *, cancel=False):
    environment = {
        **os.environ,
        "LUMEN_CODE_DIRECTORY": str(repo.working),
        "LUMEN_CODE_SSH_TARGET": "builder",
        "LUMEN_CODE_PORTS": '{"PORT":12345}',
    }
    process = subprocess.Popen(
        [os.environ["LUMEN_RUST_TOOL_BINARY"], "code-ssh-command", command],
        cwd=repo.working,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if cancel:
        time.sleep(1)
        process.terminate()
    output = process.communicate(timeout=20)[0]
    return process.returncode, output


def test_real_ssh_command_failure_artifacts_and_follow_up(ssh_target):
    repo = ssh_target
    (repo.working / "input").write_text("original")
    code, output = shell(repo, 'printf "live-output\\n"; cat input > result; printf changed > input; exit 7')
    assert (code, output) == (7, b"live-output\n")
    assert (repo.working / "result").read_text() == "original"
    assert (repo.working / "input").read_text() == "changed"
    code, output = shell(repo, "cat input; test -f result; printf followup > artifact")
    assert code == 0, output
    assert output == b"changed"
    assert (repo.working / "artifact").read_text() == "followup"
    cached=list((repo.root.parents[1] / 'remote').glob('lumen-project-*'))
    assert len(cached)==1 and (cached[0]/'.lumen-cache').read_text()=='lumen-ssh-cache-v1'
    assert (cached[0]/'working/artifact').read_text()=='followup'


def test_real_ssh_cancellation_returns_partial_files_and_stops_job(ssh_target):
    code, output = shell(ssh_target, "printf before > partial; sleep 60; printf BAD > partial", cancel=True)
    assert code == 130, output
    assert (ssh_target.working / "partial").read_text() == "before"


def test_host_key_mismatch_fails_closed_without_file_changes(ssh_target):
    (ssh_target.working / "input").write_text("keep")
    root = ssh_target.root.parents[1]
    other = root / "wrong-host"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(other)], check=True)
    known = root / "known_hosts"
    prefix = known.read_text().split(" ", 1)[0]
    known.write_text(prefix + " " + other.with_suffix(".pub").read_text())
    code, output = shell(ssh_target, "printf BAD > input")
    assert code == 125, output
    assert (ssh_target.working / "input").read_text() == "keep"


