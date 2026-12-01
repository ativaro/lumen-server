"""The sealed test environment (tests/conftest.py): a run never reaches the Lumen installed on this machine.

Synthetic folders only: the real installation is neither read nor written here.
"""
import os
import shutil
import stat
from pathlib import Path

import pytest

import conftest


def synthetic(tmp_path):
    """A sealed environment and a stand-in for the installation, both below tmp_path."""
    installed = [tmp_path / "share/lumen", tmp_path / "config/lumen-server", tmp_path / "run-user"]
    return {name: str(tmp_path / "sealed" / name) for name in conftest.SEALED_FOLDERS}, installed


def test_this_run_is_sealed():
    assert os.environ[conftest.SEAL_MARKER]
    assert Path(os.environ["HOME"]) != conftest.REAL_HOME
    assert not os.environ["XDG_RUNTIME_DIR"].startswith("/run/user/")
    assert "LUMEN_BIN_DIR" not in os.environ
    assert conftest.installation_reach(os.environ) == []
    conftest.pytest_sessionstart(None)  # does not stop this run


def test_a_sealed_environment_passes(tmp_path):
    env, installed = synthetic(tmp_path)
    env["LUMEN_DESKTOP_SOURCE"] = str(tmp_path / "source/files")  # a desktop source tree is allowed
    assert conftest.installation_reach(env, installed) == []


@pytest.mark.parametrize("name,where", [
    ("HOME", "share"),  # the folder around the installed one
    ("HOME", "share/lumen"),
    ("XDG_DATA_HOME", "share"),
    ("XDG_CONFIG_HOME", "config/lumen-server"),
    ("XDG_RUNTIME_DIR", "run-user/1000"),
    ("XDG_RUNTIME_DIR", "run-user"),
    ("LUMEN_TEST_DESKTOP_FILES", "share/lumen/files"),
    ("LUMEN_DESKTOP_SOURCE", "share/lumen/files"),
    ("LUMEN_DESKTOP_FILES", "share/lumen/files"),
])
def test_a_folder_of_the_installation_stops_the_run(tmp_path, name, where):
    env, installed = synthetic(tmp_path)
    env[name] = str(tmp_path / where)
    assert [line.split()[0] for line in conftest.installation_reach(env, installed)] == [name]


def test_a_link_into_the_installation_stops_the_run(tmp_path):
    env, installed = synthetic(tmp_path)
    (tmp_path / "link").symlink_to(tmp_path / "share/lumen")
    env["HOME"] = str(tmp_path / "link")
    assert conftest.installation_reach(env, installed)


@pytest.mark.parametrize("name", conftest.SEALED_FOLDERS)
def test_an_unset_or_relative_folder_stops_the_run(tmp_path, name):
    env, installed = synthetic(tmp_path)
    del env[name]
    assert conftest.installation_reach(env, installed)
    env[name] = "home"
    assert conftest.installation_reach(env, installed)


def test_the_installed_programs_folder_stops_the_run(tmp_path):
    env, installed = synthetic(tmp_path)
    env["LUMEN_BIN_DIR"] = str(tmp_path / "sealed/bin")
    assert conftest.installation_reach(env, installed) == ["LUMEN_BIN_DIR ist gesetzt (installierte Programme)"]


def test_the_session_start_ends_the_run_with_a_german_message(monkeypatch):
    monkeypatch.setenv("LUMEN_BIN_DIR", "/nonexistent/bin")
    with pytest.raises(pytest.exit.Exception, match="nicht von der installierten Lumen-Version") as raised:
        conftest.pytest_sessionstart(None)
    assert "LUMEN_BIN_DIR" in str(raised.value) and raised.value.returncode == 2


def test_a_bare_run_seals_itself(monkeypatch):
    for name in (*conftest.SEALED_FOLDERS, "LUMEN_BIN_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        monkeypatch.setenv(name, "/nonexistent/" + name)  # restored afterwards
    monkeypatch.delenv(conftest.SEAL_MARKER)
    conftest.seal_environment()
    root = Path(os.environ[conftest.SEAL_MARKER])
    try:
        assert conftest.installation_reach(os.environ) == []
        assert all(Path(os.environ[name]).is_relative_to(root) for name in conftest.SEALED_FOLDERS)
        assert stat.S_IMODE(Path(os.environ["XDG_RUNTIME_DIR"]).stat().st_mode) == 0o700
        assert "LUMEN_BIN_DIR" not in os.environ and "DBUS_SESSION_BUS_ADDRESS" not in os.environ
        assert len(os.environ["XDG_RUNTIME_DIR"] + "/lumen/service.sock") < 100  # UNIX socket path limit
    finally:
        shutil.rmtree(root, ignore_errors=True)
