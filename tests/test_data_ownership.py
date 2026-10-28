"""Risk-first ownership canary: disposable database, isolated schema, no runtime import."""
from contextlib import contextmanager
import os
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.errors import ForeignKeyViolation, InsufficientPrivilege, NotNullViolation, UniqueViolation
from pydantic import BaseModel, ConfigDict, ValidationError
import pytest

from server.data_ownership import DataOwner, parse_owner, register_owner


def test_owner_adapters_are_reused_across_connections(monkeypatch):
    from psycopg import adapters
    from psycopg.adapt import AdaptersMap, PyFormat
    from psycopg.pq import Format
    from psycopg.types.composite import CompositeInfo

    oid = 610001
    monkeypatch.setattr(CompositeInfo, 'fetch', lambda *args: CompositeInfo(
        'lumen_data_owner', oid, oid + 1,
        field_names=('user_id', 'project_id'), field_types=(2950, 2950)))
    registered = []
    for _ in range(30):
        db = SimpleNamespace(adapters=AdaptersMap(adapters))
        register_owner(db)
        registered.append((db.adapters.get_loader(oid, Format.TEXT),
                           db.adapters.get_loader(oid, Format.BINARY),
                           db.adapters.get_dumper(DataOwner, PyFormat.TEXT),
                           db.adapters.get_dumper(DataOwner, PyFormat.BINARY)))
    assert all(value == registered[0] for value in registered)
    oid += 2
    other = SimpleNamespace(adapters=AdaptersMap(adapters))
    register_owner(other)
    assert other.adapters.get_loader(oid, Format.TEXT) is not registered[0][0]
    assert adapters.types.get(610001) is None


DDL = '''
CREATE SCHEMA {ns};
CREATE TYPE {ns}.lumen_data_owner AS (user_id uuid, project_id uuid);
CREATE TYPE {ns}.other_owner AS (user_id uuid, project_id uuid);
CREATE TABLE {ns}.users (id uuid PRIMARY KEY, active boolean NOT NULL DEFAULT true);
CREATE TABLE {ns}.projects (
 id uuid PRIMARY KEY, owner_id uuid NOT NULL REFERENCES {ns}.users(id), UNIQUE(owner_id,id)
);
CREATE TABLE {ns}.project_members (
 project_id uuid REFERENCES {ns}.projects(id), user_id uuid REFERENCES {ns}.users(id),
 role text NOT NULL CHECK(role IN ('manager','editor','reader')), PRIMARY KEY(project_id,user_id)
);
CREATE TABLE {ns}.content (
 id uuid PRIMARY KEY, data_owner {ns}.lumen_data_owner NOT NULL,
 owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED NOT NULL REFERENCES {ns}.users(id),
 owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 title text NOT NULL, parent_id uuid, object_key text NOT NULL,
 FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES {ns}.projects(owner_id,id),
 UNIQUE(id,data_owner), UNIQUE NULLS NOT DISTINCT(data_owner,parent_id,title),
 FOREIGN KEY(parent_id,data_owner) REFERENCES {ns}.content(id,data_owner)
);
CREATE FUNCTION {ns}.lumen_data_role(value {ns}.lumen_data_owner) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT CASE WHEN (value).project_id IS NULL
   THEN CASE WHEN (value).user_id=u.id THEN 'manager' END
   ELSE (SELECT CASE WHEN p.owner_id=u.id THEN 'manager' ELSE m.role END
     FROM {ns}.projects p LEFT JOIN {ns}.project_members m ON m.project_id=p.id AND m.user_id=u.id
     WHERE p.id=(value).project_id AND p.owner_id=(value).user_id) END
 FROM {ns}.users u WHERE u.id=nullif(current_setting('lumen.user_id',true),'')::uuid AND u.active
$$;
REVOKE ALL ON FUNCTION {ns}.lumen_data_role({ns}.lumen_data_owner) FROM PUBLIC;
GRANT USAGE ON SCHEMA {ns} TO lumen_app;
GRANT USAGE ON TYPE {ns}.lumen_data_owner TO lumen_app;
GRANT EXECUTE ON FUNCTION {ns}.lumen_data_role({ns}.lumen_data_owner) TO lumen_app;
ALTER TABLE {ns}.content ENABLE ROW LEVEL SECURITY;
CREATE POLICY content_read ON {ns}.content FOR SELECT USING({ns}.lumen_data_role(data_owner) IS NOT NULL);
CREATE POLICY content_write ON {ns}.content FOR ALL
 USING({ns}.lumen_data_role(data_owner) IN ('manager','editor'))
 WITH CHECK({ns}.lumen_data_role(data_owner) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE,DELETE ON {ns}.content TO lumen_app;
'''


@pytest.fixture
def canary(isolated_database):
    dsn = os.environ['LUMEN_DATABASE_URL']
    name = 'owner_canary_' + uuid4().hex
    user, editor, reader, stranger, first, second = (uuid4() for _ in range(6))
    with psycopg.connect(dsn, autocommit=True) as db:
        assert db.info.server_version >= 180000
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version='156_mobile_code_events.sql'").fetchone()
        assert db.execute('SELECT count(*) FROM public.users').fetchone()[0] == 0
        db.execute(sql.SQL(DDL).format(ns=sql.Identifier(name)))
        register_owner(db, type_name=name + '.lumen_data_owner')
        for identity in (user, editor, reader, stranger):
            db.execute(sql.SQL('INSERT INTO {}.users VALUES(%s,true)').format(sql.Identifier(name)), (identity,))
        for identity in (first, second):
            db.execute(sql.SQL('INSERT INTO {}.projects VALUES(%s,%s)').format(sql.Identifier(name)), (identity,user))
        for identity, role in ((editor,'editor'),(reader,'reader')):
            db.execute(sql.SQL('INSERT INTO {}.project_members VALUES(%s,%s,%s)').format(sql.Identifier(name)), (first,identity,role))
        ids = [uuid4() for _ in range(3)]
        for identity, project in zip(ids, (None, first, second)):
            db.execute(sql.SQL('INSERT INTO {}.content(id,data_owner,title,object_key) VALUES(%s,%s,%s,%s)').format(sql.Identifier(name)),
                       (identity,DataOwner(user,project),'Same root',str(identity)))
        case = SimpleNamespace(dsn=dsn, name=name, db=db, user=user, editor=editor, reader=reader,
                               stranger=stranger, first=first, second=second, ids=ids)
        try:
            yield case
        finally:
            db.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(name)))


@contextmanager
def acting(case, user):
    with psycopg.connect(case.dsn) as db:
        register_owner(db, type_name=case.name + '.lumen_data_owner')
        db.execute('SET LOCAL ROLE lumen_app')
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(user),))
        yield db


def content(case, suffix=''):
    return sql.SQL('SELECT id,data_owner,title,object_key FROM {}.content ' + suffix).format(sql.Identifier(case.name))


def test_value_keys_and_pydantic_are_typed_immutable_and_not_container_ids():
    class Context(BaseModel):
        model_config = ConfigDict(extra='forbid')
        owner: DataOwner
    user, project = UUID('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'), uuid4()
    for owner in (DataOwner(user),DataOwner(user,project)):
        assert parse_owner(str(owner)) == owner
        assert Context(owner=tuple(str(v) if v else None for v in owner)).owner == owner
        with pytest.raises(AttributeError):
            owner.user_id = project
    assert str(DataOwner(user)) == str(user)
    assert str(DataOwner(user,project)) == str(user) + '/' + str(project)
    for value in ('', '/', str(user)+'/', str(user)+'/None', str(user)+'/'+str(project)+'/x', user.hex, str(user).upper(), None):
        with pytest.raises((ValueError, TypeError)):
            parse_owner(value)
    for owner in ((None,None),('invalid',None)):
        with pytest.raises(ValidationError):
            Context(owner=owner)


def test_private_null_constraints_owner_pair_and_parent_identity(canary):
    c = canary
    insert = sql.SQL('INSERT INTO {}.content(id,data_owner,title,parent_id,object_key) VALUES(%s,%s,%s,%s,%s)').format(sql.Identifier(c.name))
    for owner, error in ((None,NotNullViolation),(DataOwner(None),NotNullViolation),
                         (DataOwner(uuid4()),ForeignKeyViolation),(DataOwner(c.editor,c.first),ForeignKeyViolation)):
        with pytest.raises(error):
            c.db.execute(insert, (uuid4(),owner,'Invalid',None,'untouched'))
    for owner in (DataOwner(c.user),DataOwner(c.user,c.second)):
        with pytest.raises(ForeignKeyViolation):
            c.db.execute(insert, (uuid4(),owner,'Wrong parent',c.ids[1],'untouched'))
    with pytest.raises(UniqueViolation):
        c.db.execute(insert, (uuid4(),DataOwner(c.user,c.first),'Same root',None,'untouched'))
    assert len(c.db.execute(content(c)).fetchall()) == 3
    with acting(c,c.editor) as db:
        role = sql.SQL('SELECT {}.lumen_data_role(%s)').format(sql.Identifier(c.name))
        assert db.execute(role, (DataOwner(c.editor,c.first),)).fetchone()[0] is None


def test_three_roles_revoke_and_inactive_users_fail_closed(canary):
    c = canary
    for user, expected in ((c.user,3),(c.editor,1),(c.reader,1),(c.stranger,0)):
        with acting(c,user) as db:
            assert len(db.execute(content(c)).fetchall()) == expected
    update = sql.SQL('UPDATE {}.content SET title=%s WHERE id=%s').format(sql.Identifier(c.name))
    insert = sql.SQL('INSERT INTO {}.content(id,data_owner,title,object_key) VALUES(%s,%s,%s,%s)').format(sql.Identifier(c.name))
    with acting(c,c.user) as db:
        assert db.execute(update, ('Owner changed it',c.ids[0])).rowcount == 1
    with acting(c,c.reader) as db:
        assert db.execute(update, ('Reader must not write',c.ids[1])).rowcount == 0
        with pytest.raises(InsufficientPrivilege):
            with db.transaction():
                db.execute(insert, (uuid4(),DataOwner(c.user,c.first),'Reader must not insert','untouched'))
    with acting(c,c.editor) as db:
        assert db.execute(update, ('Editor changed it',c.ids[1])).rowcount == 1
        c.db.execute(sql.SQL('DELETE FROM {}.project_members WHERE user_id=%s').format(sql.Identifier(c.name)), (c.editor,))
        assert db.execute(content(c)).fetchall() == []
        assert db.execute(update, ('Revoked must not write',c.ids[1])).rowcount == 0
    c.db.execute(sql.SQL('UPDATE {}.users SET active=false WHERE id=%s').format(sql.Identifier(c.name)), (c.reader,))
    with acting(c,c.reader) as db:
        assert db.execute(content(c)).fetchall() == []


def test_connection_local_adapters_and_rollback_preserve_existing_ids(canary):
    c = canary
    with psycopg.connect(c.dsn) as first, psycopg.connect(c.dsn) as second:
        a = register_owner(first, type_name=c.name + '.lumen_data_owner')
        b = register_owner(second, type_name=c.name + '.other_owner')
        assert a.oid != b.oid
        owner = DataOwner(c.user,c.first)
        assert first.execute('SELECT %s', (owner,)).fetchone()[0] == owner
        assert second.execute('SELECT %s', (owner,)).fetchone()[0] == owner
        assert first.execute('SELECT pg_typeof(%s)::text', ([owner],)).fetchone()[0] == c.name + '.lumen_data_owner[]'
        found = first.execute(content(c) + sql.SQL(' WHERE data_owner=ANY(%s) ORDER BY id'),
                              ([DataOwner(c.user),owner],)).fetchall()
        assert {row[0] for row in found} == set(c.ids[:2])
        assert first.adapters.types[c.name + '.lumen_data_owner'].oid == a.oid
        with psycopg.connect(c.dsn) as unregistered:
            assert unregistered.adapters.types.get(a.oid) is None
            assert register_owner(unregistered, required=False, type_name=c.name+'.missing_owner') is None
            with pytest.raises(ValueError, match='not installed'):
                register_owner(unregistered, type_name=c.name+'.missing_owner')
        before = first.execute(content(c) + sql.SQL(' ORDER BY id')).fetchall()
        with first.transaction(force_rollback=True):
            first.execute(sql.SQL('DELETE FROM {}.content WHERE id=%s').format(sql.Identifier(c.name)), (c.ids[0],))
            first.execute(sql.SQL('INSERT INTO {}.content(id,data_owner,title,object_key) VALUES(%s,%s,%s,%s)').format(sql.Identifier(c.name)),
                          (uuid4(),DataOwner(c.user),'Temporary','temporary-only'))
        assert first.execute(content(c) + sql.SQL(' ORDER BY id')).fetchall() == before
        assert all(row[3] == str(row[0]) for row in before)
