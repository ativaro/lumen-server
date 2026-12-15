import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
import yaml

spec = importlib.util.spec_from_file_location("recovery", Path(__file__).parents[1] / "deploy/recovery.py")
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


def test_private_key_and_non_overwriting_restore(tmp_path, monkeypatch):
    key = tmp_path / "password"
    key.write_text("synthetic")
    key.chmod(0o644)
    with pytest.raises(ValueError):
        recovery.private(key)
    key.chmod(0o600)
    assert recovery.private(key) == key
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep").write_text("Original")
    client = Mock()
    monkeypatch.setattr(recovery, "restic", lambda _: client)
    with pytest.raises(ValueError):
        recovery.restore(SimpleNamespace(destination=str(occupied)))
    client.assert_not_called()
    assert (occupied / "keep").read_text() == "Original"


def test_snapshot_failure_restarts_stopped_services(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery, "ROOT", tmp_path)
    monkeypatch.setattr(recovery, "restic", lambda _: Mock())
    monkeypatch.setattr(recovery, "run", lambda args, **kwargs: "" if "status" in args else "test-commit")
    monkeypatch.setattr(recovery, "backup_size", lambda: 0)
    calls = []

    def compose(*args, **kwargs):
        calls.append(args)
        if "psql" in args:
            return "0"
        if "pg_dump" in args:
            raise RuntimeError("disk full")
        return ""

    monkeypatch.setattr(recovery, "compose", compose)
    with pytest.raises(RuntimeError):
        recovery.backup(SimpleNamespace(init=False))
    # What uses api's network is cut off when only api restarts: it stops and starts with api.
    services = yaml.safe_load((Path(__file__).parents[1] / "compose.yaml").read_text())["services"]
    shared = {name for name, service in services.items() if service.get("network_mode") == "service:api"}
    assert shared
    for action in ("stop", "start"):
        call = next(call for call in calls if call[0] == action)
        assert {"api", *shared} <= set(call)
    assert calls[-1] == ("start", "rest", "api", "code-runtime", "worker", "web")
    assert not list((tmp_path / ".runtime").glob("lumen-recovery-*"))


@pytest.mark.parametrize("occupied", ["container", "volume"])
def test_restore_on_an_occupied_host_stops_before_copying(tmp_path, monkeypatch, occupied):
    client = Mock()
    monkeypatch.setattr(recovery, "restic", lambda _: client)
    monkeypatch.setattr(recovery, "run", lambda args: "existing" if args[1] == {"container": "ps", "volume": "volume"}[occupied] else "")
    destination = tmp_path / "new"
    with pytest.raises(ValueError, match="fresh Docker host"):
        recovery.restore(SimpleNamespace(destination=destination, project="new"))
    assert not destination.exists()
    client.assert_not_called()


def test_second_restore_cannot_claim_the_same_empty_directory(tmp_path):
    destination = tmp_path / "new"
    with recovery.empty_destination(destination):
        with pytest.raises(BlockingIOError), recovery.empty_destination(destination):
            pytest.fail("second restore obtained the same destination")
    assert list(destination.iterdir()) == []
