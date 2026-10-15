"""Compatibility for persisted pre-account sync targets; never a new UI choice."""

from uuid import UUID
from fastapi import HTTPException
from .content import access


def checked_legacy(value, user, write=False):
    if value is None:
        return None
    try:
        identity = UUID(str(value))
    except (TypeError, ValueError):
        raise HTTPException(422, 'Ungültige alte Abgleichbindung.') from None
    access(user, identity, write)
    return identity


def legacy_query_scope(request, user, write=False):
    if 'workspace_id' in request.query_params:
        raise HTTPException(410, 'Bereichsauswahl wird nicht mehr unterstützt.')
    return checked_legacy(request.query_params.get('workspace'), user, write)


def reject_scope(request):
    if {'workspace', 'workspace_id'} & set(request.query_params):
        raise HTTPException(410, 'Dieser alte Bereichsfilter wird nicht mehr unterstützt. Lumen aktualisieren.')


async def legacy_form_scope(request, user):
    return checked_legacy((await request.form()).get('workspace'), user, True)


def legacy_model_scope(body, user):
    extra = body.model_extra or {}
    if set(extra) - {'workspace'}:
        raise HTTPException(422, 'Unbekannte Übertragungsfelder.')
    return checked_legacy(extra.get('workspace'), user, True)


def legacy_task(body, user):
    from .jobs import NewTask, TaskRequest
    from .content import personal_storage
    extra = body.model_extra or {}
    if set(extra) - {'workspace_id'}:
        raise HTTPException(422, 'Unbekannte Auftragsfelder.')
    fields = body.model_dump(exclude=set(extra))
    target = checked_legacy(extra.get('workspace_id'), user, True)
    if target is None:
        return TaskRequest(**fields)
    if target != personal_storage(user):
        raise HTTPException(403, 'Die alte Auftragsbindung gehört nicht zu diesem Konto.')
    return NewTask(**fields, workspace_id=target)
