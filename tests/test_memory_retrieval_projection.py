"""Bound the ranking snapshot without changing returned documents or permissions."""

import pytest

from server.db import connection
from server import memory_retrieval as retrieval
from test_auth import account


class SnapshotConnection:
    def __init__(self, db, *, legacy=False):
        self.db = db
        self.legacy = legacy
        self.rows = []

    def execute(self, sql, parameters=None):
        if "ORDER BY id LIMIT 5001" not in sql:
            return self.db.execute(sql, parameters)
        if self.legacy:
            sql = sql.replace("left(body,20000) AS body", "body", 1)
        self.rows = self.db.execute(sql, parameters).fetchall()
        return self

    def fetchall(self):
        return self.rows


def add(client, kind, title, body, allowed=True):
    permission = "confirmed" if kind == "memory" else "ai_allowed"
    response = client.post("/api/documents", json={
        "kind": kind, "title": title, "body": body, permission: allowed,
    })
    response.raise_for_status()
    return response.json()


@pytest.mark.parametrize("kind", ["memory", "note"])
def test_unicode_projection_matches_full_snapshot_and_reduces_transfer(isolated_database, monkeypatch, kind):
    client, user = account()
    bodies = {}
    lengths = (0, 15999, 16000) if kind == "memory" else (0, 19999, 20000, 20001, 200000)
    for number, length in enumerate(lengths):
        body = (str(number) + "🙂e\u0301漢" * 50000)[:length]
        row = add(client, kind, "Projektionsprobe", body)
        bodies[row["id"]] = body

    snapshots = []

    def semantic(entries, query, **kwargs):
        snapshots.append({entry.id: entry.text for entry in entries})
        return dict(scores={}, excerpts={})

    monkeypatch.setattr(retrieval, "retrieve", semantic)
    find = retrieval.memories if kind == "memory" else retrieval.notes
    with connection(user["id"]) as db:
        legacy = SnapshotConnection(db, legacy=True)
        expected = find(legacy, "Projektionsprobe")
        projected = SnapshotConnection(db)
        actual = find(projected, "Projektionsprobe")

    assert actual == expected
    assert {str(row["id"]): row["body"] for row in actual} == bodies
    assert snapshots == [{key: body[:20000] for key, body in bodies.items()}] * 2
    before = sum(len(row["body"].encode("utf-8")) for row in legacy.rows)
    after = sum(len(row["body"].encode("utf-8")) for row in projected.rows)
    assert before == sum(len(body.encode("utf-8")) for body in bodies.values())
    assert after == sum(len(body[:20000].encode("utf-8")) for body in bodies.values())
    if kind == "memory":
        assert before == after
    else:
        assert before > after
    assert all("workspace_id" not in row for row in actual)


@pytest.mark.parametrize("kind", ["memory", "note"])
def test_projection_preserves_visibility_and_post_model_revision_checks(isolated_database, monkeypatch, kind):
    client, user = account()
    other, _ = account()
    denied = add(client, kind, "Nicht freigegeben", "privat", allowed=False)
    foreign = add(other, kind, "Fremd", "privat")
    deleted = add(client, kind, "Gelöscht", "privat")
    response = client.delete("/api/documents/" + deleted["id"], params={"revision": deleted["revision"]})
    response.raise_for_status()
    forbidden = {row["id"] for row in (denied, foreign, deleted)}
    permission = "confirmed" if kind == "memory" else "ai_allowed"
    find = retrieval.memories if kind == "memory" else retrieval.notes

    for legacy in (True, False):
        for number, change in enumerate(("revision=revision+1", permission + "=false", "deleted=true")):
            title = f"Mutationsprobe{int(legacy)}{number}"
            visible = add(client, kind, title, "🙂e\u0301漢" * (3500 if kind == "memory" else 6000))
            with connection(user["id"]) as db:
                def semantic(entries, query, **kwargs):
                    assert not forbidden.intersection(entry.id for entry in entries)
                    entry = next(entry for entry in entries if entry.id == visible["id"])
                    assert entry.text == visible["body"][:20000]
                    db.execute("UPDATE documents SET " + change + " WHERE id=%s", (visible["id"],))
                    return dict(scores={(entry.id, entry.revision): .9}, excerpts={})

                monkeypatch.setattr(retrieval, "retrieve", semantic)
                assert find(SnapshotConnection(db, legacy=legacy), title) == []
