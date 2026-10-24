import uuid
from server.db import connection, migrate
from server.identity import create_user
from server.data_ownership import DataOwner


def test_personal_data_owners_are_users_and_remain_isolated():
    migrate()
    a = create_user("a-" + uuid.uuid4().hex + "@test.invalid", "A", "a sufficiently long test phrase")
    b = create_user("b-" + uuid.uuid4().hex + "@test.invalid", "B", "a sufficiently long test phrase")
    assert a['data_owner'] == DataOwner(a['id']) and b['data_owner'] == DataOwner(b['id'])
    with connection(a["id"]) as db:
        assert db.execute("SELECT lumen_data_role(%s) AS role", (b['data_owner'],)).fetchone()['role'] is None
        assert db.execute("SELECT lumen_data_role(%s) AS role", (a['data_owner'],)).fetchone()['role'] == 'manager'
        role = db.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        assert role == {"rolsuper": False, "rolbypassrls": False}
