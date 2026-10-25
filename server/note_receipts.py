"""Receipts commit with the document; retries return its current, authorized state."""
import hashlib
import json
from fastapi import HTTPException


def fingerprint(body, identity, *, legacy_owner=None):
    payload = body.model_dump(mode='json', exclude={'operation_id'})
    if legacy_owner is not None:
        payload.pop('data_owner')
        payload['workspace_id'] = str(legacy_owner)
    return hashlib.sha256(json.dumps([str(identity), payload], sort_keys=True).encode()).hexdigest()


def begin(db, user, body, identity=None):
    if not body.operation_id:
        return None
    # Serialize all receipts for this user to enforce the bounded quota as well.
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('note-receipts:'+str(user['id']),))
    receipt = db.execute('SELECT * FROM note_receipts WHERE user_id=%s AND operation_id=%s', (user['id'], body.operation_id)).fetchone()
    if receipt:
        expected = fingerprint(body, identity)
        legacy = (identity is None and receipt.get('legacy_create_owner') is not None
                  and getattr(body, 'data_owner', None) == receipt.get('legacy_create_data_owner'))
        if receipt['fingerprint'] != expected and legacy:
            expected = fingerprint(body, identity, legacy_owner=receipt['legacy_create_owner'])
        if receipt['fingerprint'] != expected:
            raise HTTPException(409, 'Diese Übertragungskennung wurde bereits anders verwendet.')
        row = db.execute('SELECT * FROM documents WHERE id=%s', (receipt['document_id'],)).fetchone()
        if not row or (legacy and row['data_owner'] != receipt['legacy_create_data_owner']):
            raise HTTPException(403, 'Die Freigabe dieses Eintrags wurde entzogen.')
        return row
    if db.execute('SELECT count(*) n FROM note_receipts').fetchone()['n'] >= 50000:
        raise HTTPException(507, 'Zu viele gespeicherte Übertragungsquittungen. Serververwaltung kontaktieren.')


def finish(db, user, body, row, identity=None):
    if body.operation_id:
        db.execute('INSERT INTO note_receipts(user_id,operation_id,fingerprint,document_id) VALUES(%s,%s,%s,%s)',
                   (user['id'], body.operation_id, fingerprint(body, identity), row['id']))
