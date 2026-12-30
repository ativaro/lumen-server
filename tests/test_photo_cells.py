"""Indexed GPS cells must preserve the library's exact centroids and permission boundaries."""
import pytest
from psycopg.types.json import Jsonb
from database import connection
from photo_fixtures import shared_library, revoke
from test_photo_search import picture, page, hits
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_stored_cell_tracks_metadata_and_uses_the_owner_index(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = picture((client, user), 'GPS', place=(47.37, 8.54))
    with connection() as db:
        assert db.execute("SELECT cell FROM photos WHERE file_id=%s", (photo,)).fetchone()["cell"] == "473:85"
        for at, expected in [((-0.01,-8.59), "-1:-86"), ((90,180),"900:1800"),
                             ((-90,-180),"-900:-1800"), ((90.01,0),None), ((0,-181), None),
                             ((None,1),None), (("47.37",8.54), None)]:
            metadata = dict(latitude=at[0], longitude=at[1])
            row = db.execute("UPDATE photos SET metadata=%s WHERE file_id=%s RETURNING cell,metadata",
                             (Jsonb(metadata),photo)).fetchone()
            assert row["cell"] == expected and row["metadata"] == metadata
        assert db.execute("""SELECT 1 FROM pg_indexes WHERE tablename='photos'
                             AND indexdef LIKE '%%(owner_user_id, owner_project_id, cell)%%'""").fetchone()


def test_visible_projects_and_private_photos_share_a_cell_but_not_its_contents(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    guest, member = account()
    outsider, _ = account()
    project = shared_library(client, member)
    common = picture((client,user), "Brunnen", place=(52.5219, 13.4132), owner=project)
    private = picture((client,user), "Bahn", place=(52.5221, 13.4134))
    for who, expected, lat in [(client, {common,private}, 52.522), (guest,{common},52.5219), (outsider,set(),None)]:
        places = who.get("/api/photos/places").json()["items"]
        assert {row["id"] for row in places} == ({"525:134"} if expected else set())
        if expected:
            assert places[0]["latitude"] == pytest.approx(lat)
            assert places[0]["count"] == len(expected)
            assert places[0]["locality"]["name"] == "Berlin"
        assert {r["id"] for r in page(who,"",place="525:134")["items"]} == expected
        assert set(hits(page(who,"Berlin"))) == {(i,"words") for i in expected}
    revoke(project, member)
    assert not page(guest,"Berlin")["items"]
    assert not guest.get("/api/photos/places").json()["items"]


def test_distinct_cells_seek_the_next_key_even_under_row_policies():
    from test_event_read_rule import person
    from test_large_installation import plan, SRC
    with connection() as db:
        user = person(db)
    with connection(user) as db:
        query = (SRC / "photo_cells.sql").read_text().replace("$1", "NULL")
        text = plan(db, query)
        seeks = [part for part in text.split("Limit") if "photos_owner_cell" in part]
        assert len(seeks) == 2, text
        for seek in seeks:
            assert "Sort" not in seek.split("photos_owner_cell")[0], text
            assert "owner_user_id =" in seek and "cell >" in seek, text
