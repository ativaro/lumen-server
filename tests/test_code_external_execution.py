"""The external execution boundary over a real loopback SSH server, without a local workload.

The target runs `lumen-code-agent` from `LUMEN_CODE_AGENT_DIR` (`<dir>/<arch>/lumen-code-agent`, the static
programs of `rust/code-agent`, built with `cargo build --release --target <arch>-unknown-linux-musl`). The
transfer format itself is tested in that crate."""

import hashlib
import json
import os
import platform
import shutil
import struct
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import pytest

AGENTS = Path(os.environ.get("LUMEN_CODE_AGENT_DIR", "/usr/local/lib/lumen/code-agent"))
AGENT = AGENTS / platform.machine() / "lumen-code-agent"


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
    # Arch installs sshd in /usr/bin, Debian in /usr/sbin (often outside a user's PATH).
    sshd = shutil.which("sshd", path=os.pathsep.join([os.environ.get("PATH", ""), "/usr/sbin"]))
    daemon = subprocess.Popen([sshd, "-D", "-e", "-f", str(server_config)], stderr=log)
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


def shell(repo, command, *, cancel=None):
    """Runs one job; `cancel` is a condition: once it holds, the job is asked to stop."""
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
        deadline = time.monotonic() + 15
        while not cancel() and time.monotonic() < deadline:
            time.sleep(0.05)
        process.terminate()
    output = process.communicate(timeout=20)[0]
    return process.returncode, output


def test_real_ssh_command_failure_artifacts_and_follow_up(ssh_target):
    repo = ssh_target
    remote = repo.root.parents[1] / "remote"
    (repo.working / "input").write_text("original")
    code, output = shell(repo, 'printf "live-output\\n"; cat input > result; printf changed > input; exit 7')
    assert (code, output) == (7, b"live-output\n")
    assert (repo.working / "result").read_text() == "original"
    assert (repo.working / "input").read_text() == "changed"
    code, output = shell(repo, "cat input; test -f result; printf followup > artifact")
    assert code == 0, output
    assert output == b"changed"
    assert (repo.working / "artifact").read_text() == "followup"
    cached=list(remote.glob('lumen-project-*'))
    assert len(cached)==1 and (cached[0]/'.lumen-cache').read_text()=='lumen-ssh-cache-v1'
    assert (cached[0]/'working/artifact').read_text()=='followup'
    # The agent was uploaded once, under its SHA-256 in a private folder of the build folder.
    digest = hashlib.sha256(AGENT.read_bytes()).hexdigest()
    folder = remote / ".lumen-code-agent"
    assert [path.name for path in folder.iterdir()] == [digest]
    assert folder.stat().st_mode & 0o777 == 0o700 and (folder / digest).stat().st_mode & 0o777 == 0o700
    # A copy changed on the target is replaced, never started.
    (folder / digest).write_bytes(b"#!/bin/sh\necho tampered\n")
    code, output = shell(repo, "printf again")
    assert (code, output) == (0, b"again")
    assert (folder / digest).read_bytes() == AGENT.read_bytes()


def test_real_ssh_cancellation_returns_partial_files_and_stops_job(ssh_target):
    remote = ssh_target.root.parents[1] / "remote"
    started = lambda: any(remote.glob("lumen-project-*/working/partial"))  # noqa: E731
    code, output = shell(ssh_target, "printf before > partial; sleep 60; printf BAD > partial", cancel=started)
    assert code == 130, output
    assert (ssh_target.working / "partial").read_text() == "before"


def test_transfer_limits_hold_in_both_directions(ssh_target):
    def fresh():
        """Another project of the same owner, with a cache of its own."""
        root = ssh_target.root.parent / str(uuid4())
        (root / "working").mkdir(parents=True)
        (root / "working" / "input").write_text("keep")
        return SimpleNamespace(root=root, working=root / "working")

    # A project beyond 512 MiB is not sent (a sparse file: its size counts, not its blocks).
    repo = fresh()
    with (repo.working / "large.bin").open("wb") as large:
        large.truncate(512 * 1024 * 1024 + 1)
    code, output = shell(repo, "printf BAD > input")
    assert code == 125 and b"failed" in output
    assert not list((ssh_target.root.parents[1] / "remote").glob("*/working/large.bin"))
    # Results beyond the size or file budget are not returned, and nothing of them is applied.
    for command in ("printf partial > input; truncate -s 600M big",
                    "printf partial > input; mkdir many; cd many; seq 1 100001 | xargs touch"):
        repo = fresh()
        code, output = shell(repo, command)
        assert code == 125 and b"failed" in output, (command, output)
        assert [path.name for path in repo.working.iterdir()] == ["input"]
        assert (repo.working / "input").read_text() == "keep"


def frames(stream):
    """The agent's frames up to the end or a failure."""
    while kind := stream.read(1):
        data = stream.read(struct.unpack("!I", stream.read(4))[0])
        yield kind, data
        if kind in (b"E", b"F"):
            return


@pytest.mark.parametrize("problem", ["header", "root", "key", "manifest", "archive"])
def test_the_agent_refuses_oversized_or_foreign_input(tmp_path, problem):
    root = tmp_path / "builds"
    root.mkdir(mode=0o700)
    header = dict(root=str(root), cache="a" * 64, command="printf BAD > ran", directory="", ports={})
    if problem == "root":
        root.chmod(0o755)
    if problem == "key":
        header["cache"] = "../" + "a" * 61
    raw = json.dumps(header).encode()
    data = struct.pack("!I", 65537) if problem == "header" else struct.pack("!I", len(raw)) + raw
    agent = subprocess.Popen([AGENT], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={"PATH": "/usr/bin:/bin"})
    agent.stdin.write(data)
    agent.stdin.flush()
    received = []
    for kind, value in frames(agent.stdout):
        received.append(kind)
        if kind == b"B":
            assert json.loads(value) == {}
            agent.stdin.write(struct.pack("!I", 16 * 1024 * 1024 + 1) if problem == "manifest"
                              else struct.pack("!I", 2) + b"{}" + struct.pack("!Q", 576 * 1024 * 1024 + 1))
            agent.stdin.flush()
    assert agent.wait(timeout=10) == 125 and received[-1] == b"F"
    assert received == ([b"B", b"F"] if problem in ("manifest", "archive") else [b"F"])
    assert not list(root.glob("*/working/ran"))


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


