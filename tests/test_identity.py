import uuid
from server.db import connection, migrate
from server.identity import create_user


def test_private_workspaces_are_isolated():
    migrate()
    a = create_user("a-" + uuid.uuid4().hex + "@test.invalid", "A", "a sufficiently long test phrase")
    b = create_user("b-" + uuid.uuid4().hex + "@test.invalid", "B", "a sufficiently long test phrase")
    with connection(a["id"]) as db:
        assert db.execute("SELECT id FROM workspaces WHERE id=%s", (b["workspace_id"],)).fetchone() is None
        assert db.execute("SELECT id FROM workspaces WHERE id=%s", (a["workspace_id"],)).fetchone()
        role = db.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        assert role == {"rolsuper": False, "rolbypassrls": False}
