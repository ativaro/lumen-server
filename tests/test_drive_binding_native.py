"""Native journal and queue recovery against the real API and isolated database."""

import io
import json
import os
import sys
import hashlib
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
import pytest
from test_drive_binding_migration import setup, ok, historical_stage


@pytest.fixture
def native(isolated_database, tmp_path, monkeypatch):
    source = Path(
        os.environ.get("LUMEN_DESKTOP_SOURCE", Path(__file__).resolve().parents[2] / "lumen-search-qml/files")
    )
    monkeypatch.syspath_prepend(str(source))
    if os.environ.get("LUMEN_NATIVE_SITE"):
        sys.path.append(os.environ["LUMEN_NATIVE_SITE"])
    import drive_sync as sync
    import drive_transport as transport
    import drive_binding_migration as migration
    import lumen_connect

    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    config = dict(server="https://test.invalid", token=device["token"])
    monkeypatch.setattr(lumen_connect, "read_config", lambda: config)

    def request(config, path, body=None):
        headers = {"Authorization": "Bearer " + config["token"]}
        response = (
            client.get(path, headers=headers)
            if body is None
            else client.post(path, json=body, headers=headers)
        )
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(lumen_connect, "request", request)

    class Opener:
        def open(self, req, timeout):
            data = req.data
            if data is not None and not isinstance(data, bytes):
                data = b"".join(data)
            r = client.request(
                req.get_method(),
                req.full_url.replace(config["server"], ""),
                content=data,
                headers=dict(req.header_items()),
            )
            r.raise_for_status()
            return io.BytesIO(r.content)

    monkeypatch.setattr(transport, "opener", lambda _: Opener())
    monkeypatch.setattr(sync, "HOME", tmp_path / "state")
    path = tmp_path / "drive"
    path.mkdir()
    (path / "original.txt").write_bytes(b"original")
    st = path.stat()
    root = dict(
        id=uuid4().hex,
        path=str(path),
        identity=[st.st_dev, st.st_ino],
        folder=None,
        workspace=str(user["legacy_target"]),
        enabled=False,
        entries={
            file["family"]: dict(
                path=file["name"],
                base=dict(
                    path=file["name"],
                    hash=file["sha256"],
                    trashed=False,
                    revision=file["revision"],
                    id=file["id"],
                ),
            )
        },
        dirs={},
        cache=sync.inventory(config),
        conflicts={},
        status="old",
        device=device["id"],
    )
    sync.save(dict(scope=sync.scope(config), roots=[root]))
    return sync, migration, client, root, path, config, owner, user


def queued(sync, root, path, payload=b"queued", replacement=False):
    state = sync.read()
    root = state["roots"][0]
    request = str(uuid4())
    staged = ".lumen-drive/outgoing-" + request
    (path / ".lumen-drive").mkdir(exist_ok=True)
    (path / staged).write_bytes(payload)
    name = "original.txt" if replacement else "queued.txt"
    (path / name).write_bytes(payload)
    key = next(iter(root["entries"])) if replacement else request
    previous = root["cache"]["files"][key] if replacement else None
    root["entries"].setdefault(key, dict(path=name, base=None, request_id=request))
    root["entries"][key]["pending"] = dict(
        request_id=request,
        hash=hashlib.sha256(payload).hexdigest(),
        path=name,
        folder=None,
        previous=previous,
        staged=staged,
    )
    sync.save(state)
    return request, staged


def test_lost_reply_local_restart_staging_and_later_local_edit(native, monkeypatch):
    sync, migration, client, root, path, config, owner, user = native
    request, staged = queued(sync, root, path)
    proposal = migration.preview(root["id"], name="Converted")
    original = sync.request
    lost = [True]

    def uncertain(config, route, body=None):
        result = original(config, route, body)
        if route.startswith("/migrations/") and route != "/migrations/preview" and lost[0]:
            lost[0] = False
            raise OSError("lost reply after commit")
        return result

    monkeypatch.setattr(sync, "request", uncertain)
    with pytest.raises(OSError, match="lost reply"):
        migration.apply(root["id"], proposal)
    paused = sync.read()["roots"][0]
    assert not paused["enabled"] and paused["folder"] is None
    identity = paused["migration"]["id"]
    assert (path / staged).read_bytes() == b"queued"
    assert (path / ".lumen-drive/migrations" / identity / request).read_bytes() == b"queued"
    assert (
        json.loads((sync.HOME / "migrations" / (identity + ".json")).read_text())["entries"][request][
            "pending"
        ]["staged"]
        == staged
    )
    (path / "queued.txt").write_bytes(b"newer local bytes")
    # Reload persistent state, exactly as after a process restart.
    migrated = migration.apply(root["id"])
    assert migrated["id"] == root["id"] and migrated["folder"] == proposal["plan"]["folder"]
    assert migrated["entries"][request]["pending"]["request_id"] == request
    assert migrated["entries"][request]["pending"]["folder"] == migrated["folder"]
    sync.synchronize(root["id"])
    sync.synchronize(root["id"])
    assert (path / "queued.txt").read_bytes() == b"newer local bytes"
    assert (path / ".lumen-drive/migrations" / identity / request).read_bytes() == b"queued"
    rows = client.get("/bridge/drive/inventory").json()["items"]
    assert len(rows) == 2
    row = next(r for r in rows if r["name"] == "queued.txt")
    assert client.get("/bridge/drive/files/" + row["id"] + "/content").content == b"newer local bytes"


def test_original_upload_resolution_and_cancel_after_commit(native, monkeypatch):
    sync, migration, client, root, path, config, owner, user = native
    request, staged = queued(sync, root, path, replacement=True)
    proposal = migration.preview(root["id"], name="Converted")
    item = proposal["plan"]["uploads"][0]
    historical_stage(user, root["device"], request, item["body"])
    proposal = migration.preview(root["id"], name="Converted")
    assert not proposal["preview"]["ready"]
    migration.finish_uploads(root["id"], proposal)
    proposal = migration.preview(root["id"], name="Converted")
    assert proposal["preview"]["uploads"][0]["state"] == "completed"
    real = migration.finalize
    monkeypatch.setattr(migration, "finalize", lambda *a: (_ for _ in ()).throw(OSError("local restart")))
    with pytest.raises(OSError, match="local restart"):
        migration.apply(root["id"], proposal)
    (path / "original.txt").write_bytes(b"newer edit")
    monkeypatch.setattr(migration, "finalize", real)
    result = migration.cancel(root["id"])
    assert result["folder"] == proposal["plan"]["folder"] and not result.get("migration")
    assert not next(iter(result["entries"].values())).get("pending")
    assert (path / "original.txt").read_bytes() == b"newer edit"
    sync.synchronize(root["id"])
    row = client.get("/bridge/drive/inventory").json()["items"][0]
    assert client.get("/bridge/drive/files/" + row["id"] + "/content").content == b"newer edit"


def test_abort_before_server_commit_and_new_independent_binding(native, monkeypatch, tmp_path):
    sync, migration, client, root, path, config, owner, user = native
    proposal = migration.preview(root["id"], name="Converted")
    with pytest.raises(ValueError):
        sync.toggle(root["id"], remove=True)
    with pytest.raises(ValueError):
        sync.toggle(root["id"], True)
    actual = sync.request

    def unavailable(*args, **kwargs):
        raise OSError("network down")

    monkeypatch.setattr(sync, "request", unavailable)
    with pytest.raises(OSError, match="network down"):
        migration.apply(root["id"], proposal)
    monkeypatch.setattr(sync, "request", actual)
    result = migration.cancel(root["id"])
    assert result["folder"] is None and not result.get("migration")
    assert len(client.get("/bridge/drive/inventory").json()["folders"]) == 0
    folder = ok(client.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Independent")))
    independent = tmp_path / "independent"
    independent.mkdir()
    new = sync.configure(independent, folder["id"])
    assert new["enabled"] and len(sync.read()["roots"]) == 2
    assert sync.read()["roots"][0]["entries"] == result["entries"]


def test_changed_local_queue_requires_new_consent_and_unprepared_intent(native):
    sync, migration, client, root, path, config, owner, user = native
    state = sync.read()
    request = str(uuid4())
    (path / "queued.txt").write_bytes(b"new")
    state["roots"][0]["entries"][request] = dict(path="queued.txt", base=None, request_id=request)
    sync.save(state)
    proposal = migration.preview(root["id"], name="Converted")
    assert proposal["plan"]["uploads"][0]["request_id"] == request
    state = sync.read()
    state["roots"][0]["entries"][request]["path"] = "other.txt"
    sync.save(state)
    with pytest.raises(ValueError):
        migration.apply(root["id"], proposal)
    assert not sync.read()["roots"][0].get("migration")


def test_second_native_device_adopts_and_preserves_replacement_queue(native, monkeypatch, tmp_path):
    from test_project_sync import paired

    sync, migration, client, root, path, config, owner, user = native
    second, device = paired(owner, ["drive"])
    original = deepcopy(sync.read())
    proposal = migration.preview(root["id"], name="Converted")
    migration.apply(root["id"], proposal)
    target = proposal["plan"]["folder"]
    remote = client.get("/bridge/drive/inventory").json()["items"][0]
    second_path = tmp_path / "second"
    second_path.mkdir()
    (second_path / "original.txt").write_bytes(b"original")
    st = second_path.stat()
    old = original["roots"][0]
    old.update(path=str(second_path), identity=[st.st_dev, st.st_ino], device=device["id"])
    config["token"] = device["token"]
    monkeypatch.setattr(sync, "HOME", tmp_path / "state-b")
    original["scope"] = sync.scope(config)
    sync.save(original)
    request, staged = queued(sync, old, second_path, payload=b"B offline edit", replacement=True)
    proposal = migration.preview(root["id"], folder=target, adopt=True)
    assert proposal["preview"]["uploads"][0]["replacement_revision"] == remote["revision"]
    result = migration.apply(root["id"], proposal)
    assert result["entries"][remote["family"]]["pending"]["request_id"] == request
    # Adoption changes no remote metadata; only the subsequent normal upload creates a version.
    assert second.get("/bridge/drive/inventory").json()["items"][0]["revision"] == remote["revision"]
    sync.synchronize(root["id"])
    current = second.get("/bridge/drive/inventory").json()["items"][0]
    assert current["family"] == remote["family"] and current["folder_id"] == target
    assert second.get("/bridge/drive/files/" + current["id"] + "/content").content == b"B offline edit"


def test_independent_bindings_cannot_overlap_reserved_originals_or_pending_target(
    native, monkeypatch, tmp_path
):
    sync, migration, client, root, path, config, owner, user = native
    source = ok(client.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Original folder")))
    state = sync.read()
    state["roots"][0]["cache"]["folders"][source["id"]] = source
    sync.save(state)
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ValueError):
        sync.configure(other, source["id"])
    fresh = ok(client.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Independent")))
    sync.configure(other, fresh["id"])
    with pytest.raises(ValueError):
        migration.preview(root["id"], folder=fresh["id"])
    proposal = migration.preview(root["id"], name="Converted")
    real = migration.finalize
    monkeypatch.setattr(
        migration, "finalize", lambda *a: (_ for _ in ()).throw(OSError("crash after server commit"))
    )
    with pytest.raises(OSError):
        migration.apply(root["id"], proposal)
    third = tmp_path / "third"
    third.mkdir()
    with pytest.raises(ValueError):
        sync.configure(third, proposal["plan"]["folder"])
    monkeypatch.setattr(migration, "finalize", real)
    result = migration.apply(root["id"])
    assert result["folder"] == proposal["plan"]["folder"]
    assert len(sync.read()["roots"]) == 2


def test_mixed_adopt_completed_new_file_journal_restart_and_local_edits(native, monkeypatch, tmp_path):
    from test_project_sync import paired

    sync, migration, client, root, path, config, owner, user = native
    a_home = sync.HOME
    a_token = config["token"]
    initial = deepcopy(sync.read())
    b, device = paired(owner, ["drive"])
    b_path = tmp_path / "second"
    b_path.mkdir()
    (b_path / "original.txt").write_bytes(b"original")
    b_home = tmp_path / "state-b"
    st = b_path.stat()
    old = initial["roots"][0]
    old.update(path=str(b_path), identity=[st.st_dev, st.st_ino], device=device["id"])
    config["token"] = device["token"]
    monkeypatch.setattr(sync, "HOME", b_home)
    initial["scope"] = sync.scope(config)
    sync.save(initial)
    request, staged = queued(sync, old, b_path)
    proposal = migration.preview(root["id"], name="B proposed")
    session = historical_stage(user, device, request, proposal["plan"]["uploads"][0]["body"])
    config["token"] = a_token
    monkeypatch.setattr(sync, "HOME", a_home)
    with pytest.raises(Exception) as blocked:
        migration.preview(root["id"], name="Converted")
    assert blocked.value.response.status_code == 409
    config["token"] = device["token"]
    monkeypatch.setattr(sync, "HOME", b_home)
    proposal = migration.preview(root["id"], name="B proposed")
    migration.finish_uploads(root["id"], proposal)
    config["token"] = a_token
    monkeypatch.setattr(sync, "HOME", a_home)
    proposal = migration.preview(root["id"], name="Converted")
    migration.apply(root["id"], proposal)
    target = proposal["plan"]["folder"]
    before = {r["id"]: r for r in client.get("/bridge/drive/inventory").json()["items"]}
    config["token"] = device["token"]
    monkeypatch.setattr(sync, "HOME", b_home)
    proposal = migration.preview(root["id"], folder=target, adopt=True)
    assert proposal["preview"]["moving"]["files"] == [session["id"]]
    original_body = proposal["plan"]["uploads"][0]["body"]
    real = migration.finalize
    monkeypatch.setattr(
        migration, "finalize", lambda *a: (_ for _ in ()).throw(OSError("restart after mixed commit"))
    )
    with pytest.raises(OSError, match="restart after mixed commit"):
        migration.apply(root["id"], proposal)
    identity = sync.read()["roots"][0]["migration"]["id"]
    (b_path / "queued.txt").write_bytes(b"newer local edit")
    monkeypatch.setattr(migration, "finalize", real)
    result = migration.apply(root["id"])
    assert (
        result["folder"] == target
        and (b_path / ".lumen-drive/migrations" / identity / request).read_bytes() == b"queued"
    )
    after = {r["id"]: r for r in b.get("/bridge/drive/inventory").json()["items"]}
    unchanged = next(r for r in before.values() if r["name"] == "original.txt")
    assert after[unchanged["id"]] == unchanged
    assert after[session["id"]]["folder_id"] == target
    assert b.post("/bridge/drive/uploads/" + request, json=original_body).status_code==422
    assert ok(b.get('/bridge/drive/uploads/'+session['id']))['completed']
    sync.synchronize(root["id"])
    current = next(r for r in b.get("/bridge/drive/inventory").json()["items"] if r["name"] == "queued.txt")
    assert current["family"] == session["id"]
    assert b.get("/bridge/drive/files/" + current["id"] + "/content").content == b"newer local edit"
    assert (b_path / ".lumen-drive/migrations" / identity / request).read_bytes() == b"queued"
