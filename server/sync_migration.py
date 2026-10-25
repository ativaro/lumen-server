"""Reject retired routing fields; pending data uses explicit resource migration."""

from fastapi import HTTPException
from pydantic import BaseModel, model_validator


class ResourceRequest(BaseModel):
    @model_validator(mode='before')
    @classmethod
    def reject_removed_targets(cls, value):
        if isinstance(value, dict):
            internal = {'data_owner', 'owner_user_id', 'owner_project_id', 'legacy_receipt_owner'} - cls.model_fields.keys()
            if value.keys() & ({'workspace', 'workspace_id'} | internal):
                raise ValueError('Die alte oder interne Zielauswahl wird nicht unterstützt. Bitte die Übertragung prüfen.')
        return value


def checked_legacy(value, user, write=False):
    if value is not None:
        raise HTTPException(410, 'Die alte Zielauswahl wird nicht mehr unterstützt. Bitte die vorhandene Übertragung ausdrücklich migrieren.')
    return None


def legacy_query_scope(request, user, write=False):
    reject_scope(request)
    return None


def reject_scope(request):
    if {'workspace', 'workspace_id'} & set(request.query_params):
        raise HTTPException(410, 'Dieser alte Bereichsfilter wird nicht mehr unterstützt. Lumen aktualisieren.')


async def legacy_form_scope(request, user):
    values = await request.form()
    if {'workspace', 'workspace_id'} & set(values):
        raise HTTPException(410, 'Die alte Zielauswahl wird nicht mehr unterstützt. Bitte Lumen aktualisieren und die Übertragung prüfen.')
    return None


def legacy_model_scope(body, user):
    extra = body.model_extra or {}
    if {'workspace', 'workspace_id'} & set(extra):
        raise HTTPException(410, 'Die alte Zielauswahl wird nicht mehr unterstützt. Bitte die Übertragung prüfen.')
    if extra:
        raise HTTPException(422, 'Unbekannte Übertragungsfelder.')
    return None


def legacy_task(body, user):
    from .jobs import TaskRequest
    extra = body.model_extra or {}
    if {'workspace', 'workspace_id'} & set(extra):
        raise HTTPException(410, 'Die alte Zielauswahl wird nicht mehr unterstützt. Bitte Lumen aktualisieren.')
    if extra:
        raise HTTPException(422, 'Unbekannte Auftragsfelder.')
    fields = body.model_dump(exclude=set(extra))
    return TaskRequest(**fields)
