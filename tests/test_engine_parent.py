"""The engine launcher binds the engine to the process that started it, also when that is a container's PID 1."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from server import sandbox

LAUNCHER = Path(sandbox.__file__)


def test_declared_parent_must_be_the_actual_parent():
    assert sandbox.bound_to_parent("7", 7)
    assert sandbox.bound_to_parent("1", 1)  # the main process of a container
    assert not sandbox.bound_to_parent("7", 1)  # the starter already died
    assert not sandbox.bound_to_parent("1", 7)
    for value in ("0", "", "-1", "x", "1 "):
        assert not sandbox.bound_to_parent(value, 1), value


def run_as_main_process(tmp_path, declared):
    """Start the launcher from a process that is PID 1 in its own PID namespace, like a container's main process."""
    root = tmp_path / ("engine-" + declared)
    (root / "tmp").mkdir(parents=True)
    binary = tmp_path / ("engine-double-" + declared)
    binary.write_text('#!/bin/sh\nprintf %s "$*" > "$HOME/started"\n')
    binary.chmod(0o700)
    starter = (
        "import os, subprocess, sys\n"
        "assert os.getpid() == 1\n"
        "env = {'PATH': os.environ['PATH'], 'HOME': sys.argv[2], 'TMPDIR': sys.argv[2] + '/tmp',\n"
        "       'LUMEN_ENGINE_PARENT_PID': sys.argv[5]}\n"
        "raise SystemExit(subprocess.run([sys.executable, sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]], env=env, cwd=sys.argv[2]).returncode)\n"
    )
    result = subprocess.run(["unshare", "--user", "--map-root-user", "--pid", "--fork", "--mount-proc", sys.executable, "-c", starter,
                             str(LAUNCHER), str(root), str(binary), "39999", declared], capture_output=True, text=True, timeout=60)
    return result, root


@pytest.mark.skipif(not shutil.which("unshare"), reason="needs unshare for a private PID namespace")
def test_launcher_starts_the_engine_under_a_container_main_process(tmp_path):
    probe = subprocess.run(["unshare", "--user", "--map-root-user", "--pid", "--fork", "--mount-proc", "true"], capture_output=True)
    if probe.returncode:
        pytest.skip("unprivileged PID namespaces are not available here")
    started, root = run_as_main_process(tmp_path, "1")
    assert started.returncode == 0, started.stderr[-400:]
    assert (root / "started").read_text() == "serve --hostname 127.0.0.1 --port 39999"
    refused, other = run_as_main_process(tmp_path, "2")
    assert refused.returncode == 126 and not (other / "started").exists()
