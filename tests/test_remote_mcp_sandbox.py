"""Explicit remote MCP ports do not broaden ordinary or offline engine isolation."""

import json
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from server.sandbox import restrict


@pytest.mark.parametrize("ports", [[True], [False], [0], [-1], [65536], [1.0], ["8123"], list(range(1, 18)), "8123"])
def test_invalid_remote_ports_rejected_before_kernel_changes(ports, tmp_path):
    with pytest.raises((TypeError, ValueError)):
        restrict(tmp_path, sys.executable, 19283, tool_port=19284, remote_ports=ports)


@pytest.mark.parametrize("extra", [dict(network=False, tool_port=19284), dict(tool_port=None)])
def test_remote_ports_require_networked_native_scope(tmp_path, extra):
    with pytest.raises(ValueError):
        restrict(tmp_path, sys.executable, 19283, remote_ports=[8123], **extra)


def test_only_configured_remote_port_is_reachable_in_real_child(tmp_path):
    with socket.socket() as tool, socket.socket() as remote, socket.socket() as foreign:
        for listener in (tool, remote, foreign):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
        ports = [s.getsockname()[1] for s in (tool, remote, foreign)]
        code = """
import socket,sys
from server.sandbox import restrict
root,tool,remote,foreign=sys.argv[1:]
restrict(root,sys.executable,19283,tool_port=int(tool),remote_ports=[int(remote)])
for port in (tool,remote):socket.create_connection(('127.0.0.1',int(port)),timeout=1).close()
try:socket.create_connection(('127.0.0.1',int(foreign)),timeout=1)
except PermissionError:pass
else:raise AssertionError('Foreign service port became reachable')
"""
        result = subprocess.run([sys.executable, "-c", code, str(tmp_path), *map(str, ports)], cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr


def test_sandbox_cli_forwards_valid_remote_port_to_actual_kernel_policy(tmp_path):
    with socket.socket() as tool, socket.socket() as remote, socket.socket() as foreign:
        for listener in (tool, remote, foreign):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
        remote_port, foreign_port = remote.getsockname()[1], foreign.getsockname()[1]
        binary = tmp_path / "synthetic-engine"
        binary.write_text("#!/usr/bin/python3\nimport socket\n"
                          f"socket.create_connection(('127.0.0.1',{remote_port}),timeout=1).close()\n"
                          f"try:socket.create_connection(('127.0.0.1',{foreign_port}),timeout=1)\n"
                          "except PermissionError:pass\nelse:raise AssertionError('Foreign port allowed')\n"
                          "print('configured port only')\n")
        binary.chmod(0o700)
        runner = Path(__file__).parents[1] / "server/sandbox.py"
        result = subprocess.run([sys.executable, str(runner), str(tmp_path), str(binary), "19283", str(tool.getsockname()[1]), json.dumps([remote_port])], capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "configured port only"


@pytest.mark.parametrize("extra", ["[] trailing", "[true]", "[8123.0]", "[0]", "[65536]", json.dumps(list(range(1, 18)))])
def test_sandbox_cli_rejects_malformed_remote_port_argument(tmp_path, extra):
    runner = Path(__file__).parents[1] / "server/sandbox.py"
    result = subprocess.run([sys.executable, str(runner), str(tmp_path), "/nonexistent-fixture-engine", "19283", "19284", extra], capture_output=True, text=True, timeout=10)
    assert result.returncode == 126 and not result.stdout and not result.stderr
