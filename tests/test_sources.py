import pytest
import json
from test_auth import account
from server.db import connection


def test_mount_provenance_read_only_and_path_boundaries(monkeypatch, tmp_path):
    a, user = account()
    b, _ = account()
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    (one / "same.txt").write_text("One")
    (two / "same.txt").write_text("Two")
    (one / "escape").symlink_to(two, target_is_directory=True)
    monkeypatch.setenv(
        "LUMEN_SOURCE_ROOTS",
        json.dumps(
            {"one": {"path": str(one), "title": "NAS One"}, "two": {"path": str(two), "title": "NAS Two"}}
        ),
    )
    body = dict(root_key="one")
    assert a.post("/api/sources", json=body).status_code == 403
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    first = a.post("/api/sources", json=body)
    assert first.status_code == 200, first.text
    first = first.json()["id"]
    second = a.post("/api/sources", json={**body, "root_key": "two"}).json()["id"]
    assert a.get("/api/sources/" + first + "/browse").json()["source"] == "NAS One"
    assert a.get("/api/sources/" + first + "/content", params={"path": "same.txt"}).content == b"One"
    assert a.get("/api/sources/" + second + "/content", params={"path": "same.txt"}).content == b"Two"
    assert b.get("/api/sources/" + first + "/browse").status_code == 404
    for path in ("../two/same.txt", "/etc/passwd", "same.txt/../same.txt"):
        assert a.get("/api/sources/" + first + "/content", params={"path": path}).status_code == 400
    assert a.get("/api/sources/" + first + "/content", params={"path": "escape/same.txt"}).status_code == 503
    assert a.get("/api/sources/" + first + "/browse", params={"path": "missing"}).status_code == 503
    assert a.delete("/api/sources/" + first).status_code == 200
    assert a.get("/api/sources/" + first + "/content", params={"path": "same.txt"}).status_code == 404
    assert (one / "same.txt").read_text() == "One"


pytestmark = pytest.mark.usefixtures("isolated_database")
