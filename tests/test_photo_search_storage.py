"""Search features stay on the existing owner-scoped photo row."""
import psycopg
import pytest

from database import connection
from photo_fixtures import private_owner
from test_auth import account
from test_photos import upload


def test_search_features_on_the_analysis_row(isolated_database):
    client, user = account()
    photo = upload(client, private_owner(user))
    with connection() as db:
        db.execute("""INSERT INTO photo_analysis(file_id,data_owner,model,categories)
                      SELECT id,data_owner,'example','[]' FROM files WHERE id=%s""", (photo["id"],))
        row = db.execute("""SELECT vector,vector_model,words,words_search::text AS terms
                            FROM photo_analysis WHERE file_id=%s""", (photo["id"],)).fetchone()
        assert (row["vector"], row["vector_model"], row["words"], row["terms"]) == (None, None, None, "")
        for vector, model in [(bytes(771), "v"), (bytes(773), "v"), (None, "v"), (bytes(772), None)]:
            with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
                db.execute("UPDATE photo_analysis SET vector=%s,vector_model=%s WHERE file_id=%s",
                           (vector, model, photo["id"]))
        db.execute("UPDATE photo_analysis SET vector=%s,vector_model='v',words='Haus am Meer' WHERE file_id=%s",
                   (bytes(772), photo["id"]))
        assert db.execute("""SELECT words_search @@ plainto_tsquery('simple','meer haus') AS found
                             FROM photo_analysis WHERE file_id=%s""", (photo["id"],)).fetchone()["found"]
        db.execute("UPDATE photo_analysis SET words='' WHERE file_id=%s", (photo["id"],))
        assert db.execute("""SELECT words_search::text AS terms FROM photo_analysis
                             WHERE file_id=%s""", (photo["id"],)).fetchone()["terms"] == ""
