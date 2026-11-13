from photo_fixtures import analysis_runtime
"""Real native publication commits its event, content and task together, even after a DB fault."""

import pytest
from photo_fixtures import private_owner, running_photo
from server import photo_jobs
from server.db import connection
from test_auth import account
from test_photos import upload

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.mark.parametrize("kind", ["preview", "analysis"])
def test_photo_publication_events_commit_and_rollback_with_content(monkeypatch, tmp_path, kind):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    analysis_runtime(monkeypatch, tmp_path)
    client, user = account()
    source = upload(client, private_owner(user))
    job_kind = "photo_process" if kind == "preview" else "photo_analyze"
    task = running_photo(client, source, job_kind)
    data = (
        photo_jobs.process(task, lambda: None, lambda _: None)
        if kind == "preview"
        else {"faces": [], "categories": [{"category": "landscape", "confidence": 0.8}]}
    )

    def publish(task):
        return photo_jobs.finish(
            task, data if kind == "preview" else None, analysis=data if kind == "analysis" else None
        )

    table = "photos" if kind == "preview" else "photo_analysis"

    def changes(db):
        return db.execute(
            "SELECT kind,payload,data_owner FROM events WHERE kind='photos.changed' ORDER BY id"
        ).fetchall()

    with connection() as db:
        db.execute(
            "CREATE FUNCTION reject_photo_completion() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.state='completed' THEN RAISE EXCEPTION 'Synthetic final transaction failure'; END IF; RETURN NEW; END $$"
        )
        db.execute(
            "CREATE TRIGGER reject_photo_completion BEFORE UPDATE ON tasks FOR EACH ROW EXECUTE FUNCTION reject_photo_completion()"
        )
    try:
        with pytest.raises(RuntimeError):
            publish(task)
        with connection(user["id"]) as db:
            assert changes(db) == []
            assert not db.execute(f"SELECT 1 FROM {table} WHERE file_id=%s", (source["id"],)).fetchone()
            assert (
                db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"]
                == "running"
            )
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER reject_photo_completion ON tasks")
            db.execute("DROP FUNCTION reject_photo_completion()")
    publish(task)
    with connection(user["id"]) as db:
        assert changes(db) == [
            dict(kind="photos.changed", payload={"id": source["id"]}, data_owner=private_owner(user))
        ]
    if kind == "preview":
        data["metadata"]["width"] = 17
    again = running_photo(client, source, job_kind)
    publish(again)
    with connection(user["id"]) as db:
        assert len(changes(db)) == (2 if kind == "preview" else 1)
