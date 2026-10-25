"""Known receipts produced by source1d19 before the ownership migration."""
from uuid import UUID
from server.content import Document
from server.data_ownership import DataOwner
from server.jobs import NewTask, request_fingerprint
from server.note_receipts import fingerprint

OLD = UUID('11111111-1111-4111-8111-111111111111')
OWNER = DataOwner(UUID('33333333-3333-4333-8333-333333333333'))


def test_original_note_create_fingerprint_survives_internal_owner_format_change():
    body = Document(data_owner=OWNER,title='Original note',body='Original text',
                    operation_id=UUID('22222222-2222-4222-8222-222222222222'))
    original = '2bfc570b03b445a9cac49a78dd6870e0123c2376b99afd4b7a682efeb4ae7296'
    assert fingerprint(body,None,legacy_owner=OLD) == original
    assert fingerprint(body,None) != original
    assert fingerprint(body.model_copy(update={'body':'Changed'}),None,legacy_owner=OLD) != original
    assert fingerprint(body,None,legacy_owner=OWNER.user_id) != original


def test_original_task_create_fingerprint_survives_internal_owner_format_change():
    body = NewTask(data_owner=OWNER,prompt='Original instruction',idempotency_key='old-request')
    original = '5001f414e697c645b8b52490e8bc043fdc7b2ea4359716ed0b8109f7cf49ff92'
    assert request_fingerprint(body,legacy_owner=OLD) == original
    assert request_fingerprint(body) != original
    assert request_fingerprint(body.model_copy(update={'prompt':'Changed'}),legacy_owner=OLD) != original
    assert request_fingerprint(body,legacy_owner=OWNER.user_id) != original
