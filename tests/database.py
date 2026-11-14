"""Test database access: synthetic fixture rows and readbacks for the native backend.

The product schema is created by `lumen-backend migrate`; Python never migrates or serves data. A
connection opened with a user id runs under the same non-owner RLS role the backend uses.
"""
from contextlib import contextmanager
import hashlib
from functools import lru_cache
import os
import subprocess
from typing import NamedTuple
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.composite import CompositeInfo, register_composite


class DataOwner(NamedTuple):
    """The backend's internal `lumen_data_owner` composite (user plus optional project)."""
    user_id: UUID
    project_id: UUID | None = None

    def __str__(self):
        return str(self.user_id) + ('' if self.project_id is None else '/' + str(self.project_id))


@lru_cache(maxsize=16)
def _owner_type(name, oid, array_oid, regtype, fields, types):
    return CompositeInfo(name, oid, array_oid, regtype=regtype, field_names=fields, field_types=types)


def _make_owner(values, info):
    return DataOwner(*values)


def _owner_values(value, info):
    return value


def register_owner(db, *, required=True, type_name='public.lumen_data_owner'):
    """Load the ownership composite as DataOwner; adapters are reused across connections."""
    info = CompositeInfo.fetch(db, type_name)
    if info is None:
        if required:
            raise ValueError('Ownership database type is not installed.')
        return None
    uuid_oid = db.adapters.types['uuid'].oid
    if tuple(info.field_names) != ('user_id', 'project_id') or tuple(info.field_types) != (uuid_oid, uuid_oid):
        raise ValueError('Unexpected ownership database type.')
    info = _owner_type(info.name, info.oid, info.array_oid, info.regtype, tuple(info.field_names), tuple(info.field_types))
    register_composite(info, context=db, factory=DataOwner, make_object=_make_owner, make_sequence=_owner_values)
    return info


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def close_pool():
    """Connections are not pooled in tests; kept so fixtures can drop sessions before DROP DATABASE."""


@contextmanager
def connection(user_id=None, **_):
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], row_factory=dict_row) as db:
        register_owner(db, required=False)
        if user_id is not None:
            db.execute("SET LOCAL ROLE lumen_app")
            db.execute("SELECT set_config('lumen.user_id', %s, true)", (str(user_id),))
        yield db


def migrate(**_):
    """Bring the test database to the current schema with the backend's own migration run.

    The native run applies the historical cutover like any other pending migration; the former
    `ownership_cutover` switch of the Python runner has no counterpart and is accepted for old callers.
    """
    from native_worker import binary

    subprocess.run([str(binary()), "migrate"], check=True, stdout=subprocess.DEVNULL, timeout=600,
                   env={**os.environ, "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"])})


def database_url(value):
    if value.startswith(("postgresql://", "postgres://")):
        return value
    from psycopg.conninfo import conninfo_to_dict
    from urllib.parse import urlencode

    return "postgresql://localhost/?" + urlencode(conninfo_to_dict(value))


def origin():
    return os.environ.get('LUMEN_ORIGIN', 'https://localhost:18443')


def parse_owner(value: str) -> DataOwner:
    parts = value.split('/') if isinstance(value, str) else []
    if len(parts) not in (1, 2):
        raise ValueError('Invalid internal ownership key.')
    owner = DataOwner(UUID(parts[0]), UUID(parts[1]) if len(parts) == 2 else None)
    if str(owner) != value:
        raise ValueError('Ownership key must use canonical UUIDs.')
    return owner
