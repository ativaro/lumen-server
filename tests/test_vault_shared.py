import pytest

from uuid import uuid4
from test_auth import account

pytestmark = pytest.mark.usefixtures("vault_storage")


def test_shared_vault_roles_rotation_and_old_epoch_isolation():
    owner, _ = account()
    reader, read_user = account()
    editor, edit_user = account()
    stranger, _ = account()
    vault = owner.post("/api/vault/shared", json={"title": "Synthetic shared vault"}).json()
    root = "/api/vault/shared/" + vault["id"]
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"synthetic-ciphertext"
    first = str(uuid4())
    assert owner.post(root + "/versions/" + first + "?epoch=1", content=blob).json()["applied"]
    assert stranger.get(root + "/versions").status_code == 404
    assert reader.post(root + "/members", json={"email": edit_user["email"]}).status_code == 404
    for person, role in [(read_user, "reader"), (edit_user, "editor")]:
        assert owner.post(root + "/members", json={"email": person["email"], "role": role}).status_code == 200
    assert reader.get(root + "/versions/" + first + "/content").content == blob
    assert reader.post(root + "/versions/" + str(uuid4()) + "?epoch=1", content=blob).status_code == 403
    second = str(uuid4())
    assert editor.post(
        root + "/versions/" + second + "?epoch=1&expected=" + first, content=blob + b"2"
    ).json()["applied"]
    branch = str(uuid4())
    assert not editor.post(
        root + "/versions/" + branch + "?epoch=1&expected=" + first, content=blob + b"branch"
    ).json()["applied"]
    assert editor.post(root + "/members", json={"email": read_user["email"]}).status_code == 403
    rotated = str(uuid4())
    route = root + "/versions/" + rotated + "?epoch=1&expected=" + second + "&revoke=" + str(read_user["id"])
    assert owner.post(route, content=blob + b"2").status_code == 422
    assert owner.post(route, content=blob + b"new-key").json()["applied"]
    assert owner.post(route, content=blob + b"new-key").json()["applied"]
    assert reader.get(root + "/versions").status_code == 404
    assert reader.get("/api/vault/shared").json() == []
    assert editor.get(root + "/versions/" + first + "/content").status_code == 404
    assert editor.get(root + "/versions/" + rotated + "/content").content == blob + b"new-key"
    assert (
        editor.post(
            root + "/versions/" + str(uuid4()) + "?epoch=1&expected=" + rotated, content=blob
        ).status_code
        == 409
    )
    assert owner.get(root + "/versions/" + first + "/content").content == blob
    assert editor.delete(root + "/versions/" + first).status_code == 403
    assert owner.delete(root + "/versions/" + rotated).status_code == 409
    assert owner.delete(root + "/versions/" + first).status_code == 200
    assert stranger.get("/api/vault/personal/versions").json() == []
