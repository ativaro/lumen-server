from server.data_ownership import DataOwner
"""Drive discovery follows account access, including when resuming an older conversation."""
from uuid import uuid4

import pytest

from test_auth import account
from rust_tool_fixture import drive_tools as drive_tools, running as drive_task, invoke as drive_invoke
from test_account_assistant_context import legacy_content
from server.db import connection

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_empty_legacy_conversation_scope_does_not_hide_accessible_drive_files(drive_tools):
    client, user = account()
    _, owner = account()
    _, stranger = account()
    shared, _ = legacy_content(owner, user)
    personal_id, shared_id, foreign_id = uuid4(), uuid4(), uuid4()
    # The conversation's historical storage has no files; Drive data lives elsewhere.
    old_conversation_storage, _ = legacy_content(user)
    with connection() as db:
        for identity, storage, author in (
            (personal_id, DataOwner(user['id']), user["id"]),
            (shared_id, shared, owner["id"]),
            (foreign_id, DataOwner(stranger['id']), stranger["id"]),
        ):
            db.execute(
                """INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256)
                VALUES(%s,%s,%s,%s,'Synthetic discovery.txt','text/plain',0,%s)""",
                (identity, identity, storage, author, "0" * 64),
            )
    expected = {str(personal_id), str(shared_id)}
    assert {row["id"] for row in client.get("/api/files").json()} == expected
    for destination in (DataOwner(user['id']), old_conversation_storage):
        task = drive_task(client, user, destination=destination)
        for name in ("lumen_drive_search", "lumen_files_search"):
            rows = drive_invoke(task, name, {})
            assert {row["id"] for row in rows} == expected
            assert all("text" not in row and "workspace_id" not in row for row in rows)

    # A conversation shared with another reader must not reveal the user's private files.
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='editor' WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s",
                   (shared, user["id"]))
    shared_task = drive_task(client, user, destination=shared)
    rows = drive_invoke(shared_task, "lumen_files_search", {})
    assert [row["id"] for row in rows] == [str(shared_id)]

    # Revocation affects the next lookup, even for the resumed historical conversation.
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s", (shared, user["id"]))
    rows = drive_invoke(drive_task(client, user, destination=old_conversation_storage), "lumen_drive_search", {})
    assert [row["id"] for row in rows] == [str(personal_id)]
