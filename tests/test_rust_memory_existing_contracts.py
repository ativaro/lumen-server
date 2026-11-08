"""Run the existing human consent and source flows through native endpoints."""
import re

import pytest
from fastapi.testclient import TestClient

from test_rust_api import rust_server as rust_server
from test_memory_preferences import test_settings_are_private_revision_bound_and_gate_retrieval
from test_memory_review import (
    test_review_is_explicit_atomic_private_and_preserves_learning,
    test_permission_only_edit_preserves_automatic_but_text_edit_protects_manual,
    test_sync_content_change_requires_new_review_and_forgetting_cannot_be_approved,
)
from test_knowledge_permissions import (
    test_collection_consent_inheritance_revocation_and_sync,
    test_permission_is_account_scoped_and_prepared_proposal_is_rechecked,
    test_undo_preserves_later_edits_and_is_not_repeatable,
    test_automatic_edits_only_after_success_and_with_current_generation,
    test_worker_keeps_read_sources_valid_until_answer_then_applies,
)
from test_memory_sources import test_worker_context_receipts_recheck_sources_and_followups

# Imported scenarios retain their original assertions, including worker callbacks.
EXISTING = (
    test_settings_are_private_revision_bound_and_gate_retrieval,
    test_review_is_explicit_atomic_private_and_preserves_learning,
    test_permission_only_edit_preserves_automatic_but_text_edit_protects_manual,
    test_sync_content_change_requires_new_review_and_forgetting_cannot_be_approved,
    test_collection_consent_inheritance_revocation_and_sync,
    test_permission_is_account_scoped_and_prepared_proposal_is_rechecked,
    test_undo_preserves_later_edits_and_is_not_repeatable,
    test_automatic_edits_only_after_success_and_with_current_generation,
    test_worker_keeps_read_sources_valid_until_answer_then_applies,
    test_worker_context_receipts_recheck_sources_and_followups,
)


@pytest.fixture(autouse=True)
def native_routes(monkeypatch, request):
    original = TestClient.request
    native = None

    def route(self, method, url, **kwargs):
        nonlocal native
        if not re.fullmatch(r'/api/(memory/(preferences|review|permissions|learning-status)|knowledge-permissions|tasks/[0-9a-f-]+/sources)(\?.*)?', str(url)):
            return original(self, method, url, **kwargs)
        if native is None:
            native = request.getfixturevalue('rust_server')
        headers = dict(self.headers)
        headers.update(kwargs.pop('headers', None) or {})
        headers['Cookie'] = '; '.join(f'{key}={value}' for key, value in self.cookies.items())
        payload = {key: value for key, value in kwargs.items()
                   if value is not None and key in ('json', 'data', 'content', 'files', 'params')}
        return native.request(method, str(url), headers=headers, **payload)

    monkeypatch.setattr(TestClient, 'request', route)
