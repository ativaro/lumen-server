"""Update trust boundary and crash recovery choose one authoritative data set."""

import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
from unittest.mock import Mock
import pytest

root = Path(__file__).parents[1]
sys.path.insert(0, str(root / "deploy"))
spec = importlib.util.spec_from_file_location("lumen_update", root / "deploy/update.py")
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)


def test_release_digest_and_tar_paths(tmp_path):
    archive = tmp_path / "release.tar"
    with tarfile.open(archive, "w") as out:
        item = tarfile.TarInfo("../escape")
        item.size = 4
        out.addfile(item, io.BytesIO(b"test"))
    digest = update.recovery.digest(archive)
    stage = tmp_path / "staging"
    stage.mkdir()
    with pytest.raises(ValueError, match="checksum"):
        update.source(str(archive), "0" * 64, stage)
    with pytest.raises(ValueError, match="path"):
        update.source(str(archive), digest, stage)
    assert not (tmp_path / "escape").exists()


def test_recovery_respects_commit_boundary(tmp_path, monkeypatch):
    state = tmp_path / "update.json"
    monkeypatch.setattr(update, "STATE", state)
    monkeypatch.setattr(update, "ROOT", tmp_path / "old")
    calls = Mock()
    monkeypatch.setattr(update, "dc", calls)
    monkeypatch.setattr(update.recovery, "run", lambda *a, **k: "test-container")
    update.record(dict(phase="restoring", destination=str(tmp_path / "new"), project="synthetic"))
    update.recover()
    assert calls.call_args.args == (tmp_path / "old", "start", "rest", "api", "worker", "web")
    assert json.loads(state.read_text())["phase"] == "rolled_back"
    calls.reset_mock()
    update.record(dict(phase="committed", destination=str(tmp_path / "new"), project="synthetic"))
    update.recover()
    assert calls.call_args.args[0] == tmp_path / "new"
    assert calls.call_args.args[1:3] == ("up", "-d")
    assert not any(call.args[1] == "start" for call in calls.call_args_list)
    assert json.loads(state.read_text())["phase"] == "committed"


def test_https_redirect_does_not_leak_token():
    from urllib.request import Request

    policy = update.Redirects()
    req = Request("https://private.example/archive", headers={"Authorization": "Bearer synthetic"})
    redirect = policy.redirect_request(req, None, 302, "", {}, "https://cdn.example/archive")
    assert not redirect.has_header("Authorization")
    same = policy.redirect_request(req, None, 302, "", {}, "https://private.example/releases")
    assert same.has_header("Authorization")
    with pytest.raises(ValueError):
        policy.redirect_request(req, None, 302, "", {}, "http://private.example/archive")
