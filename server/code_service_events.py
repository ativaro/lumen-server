"""Revision-bound service input lookup; the native Code owner receives and administers events."""
from fastapi import HTTPException


def binding(db, service):
    row = db.execute('SELECT * FROM code_service_inputs WHERE service_id=%s FOR SHARE', (service['id'],)).fetchone()
    if not row or row['service_revision'] != service['revision']:
        raise HTTPException(409, 'Den Ereigniseingang dieser Dienstfassung zuerst einrichten.')
    return row
