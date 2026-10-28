"""Internal ownership value; never a selectable container or public request target."""
from typing import NamedTuple
from uuid import UUID
from functools import lru_cache

from psycopg.types.composite import CompositeInfo, register_composite


class DataOwner(NamedTuple):
    user_id: UUID
    project_id: UUID | None = None

    def __str__(self):
        if not isinstance(self.user_id, UUID) or (self.project_id is not None and not isinstance(self.project_id, UUID)):
            raise ValueError('Ownership requires a user UUID and an optional project UUID.')
        return str(self.user_id) + ('' if self.project_id is None else '/' + str(self.project_id))


def parse_owner(value: str) -> DataOwner:
    if not isinstance(value, str):
        raise ValueError('Invalid internal ownership key.')
    parts = value.split('/')
    if len(parts) not in (1, 2):
        raise ValueError('Invalid internal ownership key.')
    owner = DataOwner(UUID(parts[0]), UUID(parts[1]) if len(parts) == 2 else None)
    if str(owner) != value:
        raise ValueError('Ownership key must use canonical UUIDs.')
    return owner


@lru_cache(maxsize=16)
def _owner_type(name, oid, array_oid, regtype, fields, types):
    return CompositeInfo(name, oid, array_oid, regtype=regtype,
                         field_names=fields, field_types=types)


def _make_owner(values, info):
    return DataOwner(*values)


def _owner_values(value, info):
    return value


def register_owner(connection, *, required=True, type_name='public.lumen_data_owner'):
    info = CompositeInfo.fetch(connection, type_name)
    if info is None:
        if required:
            raise ValueError('Ownership database type is not installed.')
        return None
    uuid_oid = connection.adapters.types['uuid'].oid
    if tuple(info.field_names) != ('user_id', 'project_id') or tuple(info.field_types) != (uuid_oid, uuid_oid):
        raise ValueError('Unexpected ownership database type.')
    # Psycopg retains generated adapters by type-info and callback identity.
    info = _owner_type(info.name, info.oid, info.array_oid, info.regtype,
                       tuple(info.field_names), tuple(info.field_types))
    register_composite(info, context=connection, factory=DataOwner,
                       make_object=_make_owner, make_sequence=_owner_values)
    return info
