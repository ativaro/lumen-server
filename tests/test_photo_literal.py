"""These requests also run unchanged against the pre-search server."""
from uuid import uuid4

import pytest

from database import connection
from photo_fixtures import private_owner
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_photos import upload


@pytest.mark.parametrize("phone", [False, True])
def test_file_name_caption_album_and_last_page_match_the_original_list(monkeypatch, tmp_path, isolated_database, phone):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    if phone:
        owner, user, reader, _ = paired_mobile()
    else:
        owner, user = account()
        reader = owner
    space = private_owner(user)
    a, b, c, d = [upload(owner, space, name + ".png") for name in
                  ("Autumn Lake", "Lake in autumn", "Night", "Forest")]
    album = uuid4()
    with connection() as db:
        db.execute("INSERT INTO photo_labels(family,data_owner,caption) SELECT family,data_owner,'Autumn Lake' FROM files WHERE id=%s", (c["id"],))
        db.execute("INSERT INTO photo_albums(id,data_owner,title) VALUES(%s,%s,'Secret')", (album, space))
        db.execute("INSERT INTO photo_album_items(album_id,data_owner,family,source_id) SELECT %s,data_owner,family,id FROM files WHERE id=%s", (album,d["id"]))

    def check(term, names, cursor=None, **params):
        result = reader.get("/api/photos", params={"q": term, **params})
        assert result.status_code == 200, result.text
        page = result.json()
        assert "sense" not in page and all("match" not in r for r in page["items"])
        assert [row["name"] for row in page["items"]] == [r["name"] for r in names]
        assert page["next_cursor"] == (cursor and cursor["id"])

    check("lake", [c], c, limit=1)
    check("lake", [b,a], after=c["id"], limit=2)
    check("Autumn Lake", [c,a])
    check("Secret", [])
    check("Forest", [d], album=album)
    check("None", [])
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (c["id"],))
    check("lake", [b,a], after=c["id"])
    check("lake", [c], trash=True)
    assert reader.get("/api/photos", params={"q":"lake", "after":uuid4()}).status_code == 404
