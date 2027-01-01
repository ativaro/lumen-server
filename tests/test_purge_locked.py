"""Deleting the protected bin of the locked folder for good (`rust/src/purge/locked.rs`)."""
from uuid import uuid4

import pytest

from database import connection
from native_worker import collect_deleted
from photo_fixtures import private_owner
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_photo_locked import config, envelope, upload

URL = "/api/trash/locked"
ASSETS = "/api/photos/locked/assets"


@pytest.fixture(autouse=True)
def isolated_case(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    yield


def folder(owner):
    with connection() as db:
        db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
    owner.post("/api/photos/locked", json=config()).raise_for_status()


def sealed(owner):
    identity = str(uuid4())
    owner.put(f"{ASSETS}/{identity}", content=envelope(),
              headers={"Content-Type": "application/octet-stream"}).raise_for_status()
    return identity


def trash(owner, identity, value=True):
    asset = next(a for bin_ in (False, True)
                 for a in owner.get(ASSETS, params={"trash": bin_}).json()["items"] if a["id"] == identity)
    owner.patch(f"{ASSETS}/{identity}", json={"trashed": value, "revision": asset["revision"]}).raise_for_status()
    return identity


def shown(client, **target):
    result = client.post(URL, json=target or dict(all=True))
    assert result.status_code == 200, result.text
    return result.json()


def confirmed(review):
    return dict(ids=[item["id"] for item in review["items"]], confirmation=review["confirmation"])


def copies(tmp_path):
    return sum(1 for f in tmp_path.rglob("*") if f.is_file() and f.stat().st_size == len(envelope())
               and f.read_bytes() == envelope())


def test_a_moved_photo_leaves_no_row_and_no_sealed_object(tmp_path):
    owner, user = account()
    source = upload(owner, private_owner(user), "Secret-place.png")
    folder(owner)
    identity = sealed(owner)
    owner.post(f"{ASSETS}/{identity}/move-in", json={
        "source_id": source["id"], "revision": source["revision"], "sha256": source["sha256"]}).raise_for_status()
    collect_deleted()
    assert copies(tmp_path) == 1
    trash(owner, identity)
    review = shown(owner)
    assert review["items"] == [dict(id=identity, name="Geschütztes Foto")] and review["stays"] == []
    assert owner.post(URL, json=confirmed(review)).json() == dict(deleted=1)
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM files WHERE id=ANY(%s::uuid[])", ([identity, source["id"]],)).fetchone()["n"] == 0
        assert db.execute("SELECT count(*) n FROM photo_locked_assets").fetchone()["n"] == 0
    collect_deleted()
    assert copies(tmp_path) == 0
    # The same upload again is a new entry of the folder, never the old one in its bin.
    assert owner.get(ASSETS, params={"trash": True}).json()["items"] == []
    assert owner.post(URL, json=confirmed(review)).status_code == 409


def test_only_her_own_only_the_bin_only_what_was_shown_and_no_phone():
    owner, _ = account()
    stranger, _ = account()
    folder(owner)
    one, two, live = trash(owner, sealed(owner)), trash(owner, sealed(owner)), sealed(owner)
    review = shown(owner)
    assert sorted(i["id"] for i in review["items"]) == sorted([one, two])
    assert stranger.post(URL, json=confirmed(review)).status_code == 409
    assert stranger.post(URL, json=dict(all=True)).status_code == 409
    assert owner.post(URL, json=dict(ids=[live])).status_code == 409
    assert owner.post(URL, json=confirmed(review), headers={"X-Lumen-CSRF": "wrong"}).status_code == 403
    mobile_owner, _, phone, _ = paired_mobile()
    assert phone.post(URL, json=dict(all=True)).status_code == 403
    late = trash(owner, sealed(owner))
    trash(owner, two, False)
    assert owner.post(URL, json=confirmed(review)).status_code == 409
    trash(owner, two)
    assert owner.post(URL, json=confirmed(review)).status_code == 409
    assert owner.post(URL, json=confirmed(shown(owner, ids=[one, two]))).status_code == 200
    assert [a["id"] for a in owner.get(ASSETS, params={"trash": True}).json()["items"]] == [late]
    assert [a["id"] for a in owner.get(ASSETS).json()["items"]] == [live]
