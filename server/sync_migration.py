"""Reject internal owner fields; unknown paired task fields stay invalid."""

from fastapi import HTTPException
from pydantic import BaseModel, model_validator


class ResourceRequest(BaseModel):
    @model_validator(mode='before')
    @classmethod
    def reject_internal_targets(cls, value):
        if isinstance(value, dict):
            internal = {'data_owner', 'owner_user_id', 'owner_project_id', 'legacy_receipt_owner'} - cls.model_fields.keys()
            if value.keys() & internal:
                raise ValueError('Die interne Zielauswahl wird nicht unterstützt. Bitte die Übertragung prüfen.')
        return value


def task_request(body):
    from .jobs import TaskRequest
    if body.model_extra:
        raise HTTPException(422, 'Unbekannte Auftragsfelder.')
    return TaskRequest(**body.model_dump())
