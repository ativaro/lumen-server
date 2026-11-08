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
    test_paired_context_needs_both_capabilities_and_fresh_grant,
)
from test_memory_sources import test_worker_context_receipts_recheck_sources_and_followups
from test_memory_sync import (
    test_replication_has_own_permission_and_never_inherits_ai_consent,
    test_retry_conflicts_and_tombstones_preserve_current_revision,
    test_cursor_pagination_does_not_skip_changed_entries,
    test_categories_survive_replication_and_filter_before_pagination,
)
from test_memory_context import (
    test_live_account_context_never_requires_replication_and_rejects_old_versions,
    test_memory_context_does_not_accept_bad_versions_or_notes_only_devices,
)
from test_memory_events import (
    paired as paired,
    test_intake_consent_idempotency_bounds_and_account_isolation,
    test_durable_queue_calls_only_private_learner_then_shared_recall,
    test_waiting_or_running_event_cannot_outlive_authority,
)
from test_proposals import (
    test_exact_note_revision_and_double_approval,
    test_memory_requires_user_approval_and_expired_revoked_changes_fail,
)
from test_personas import (
    test_personal_profile_permissions_validation_and_conflicts,
    test_kate_profile_keeps_identity_overrides_and_style_boundaries,
)
from test_persona_bridge import (
    test_persona_account_default_is_current_private_and_independent_of_memory,
    test_mobile_persona_uses_account_revision_and_tasks_scope,
)

# Imported scenarios retain their original assertions, including worker callbacks.
EXISTING = (
    test_personal_profile_permissions_validation_and_conflicts,
    test_kate_profile_keeps_identity_overrides_and_style_boundaries,
    test_persona_account_default_is_current_private_and_independent_of_memory,
    test_mobile_persona_uses_account_revision_and_tasks_scope,
    test_exact_note_revision_and_double_approval,
    test_memory_requires_user_approval_and_expired_revoked_changes_fail,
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
    test_paired_context_needs_both_capabilities_and_fresh_grant,
    test_replication_has_own_permission_and_never_inherits_ai_consent,
    test_retry_conflicts_and_tombstones_preserve_current_revision,
    test_cursor_pagination_does_not_skip_changed_entries,
    test_categories_survive_replication_and_filter_before_pagination,
    test_live_account_context_never_requires_replication_and_rejects_old_versions,
    test_memory_context_does_not_accept_bad_versions_or_notes_only_devices,
    test_intake_consent_idempotency_bounds_and_account_isolation,
    test_durable_queue_calls_only_private_learner_then_shared_recall,
    test_waiting_or_running_event_cannot_outlive_authority,
)


@pytest.fixture(autouse=True)
def native_routes(monkeypatch, request):
    original = TestClient.request
    native = None

    def route(self, method, url, **kwargs):
        nonlocal native
        if not re.fullmatch(r'(/api/(persona|memory/(preferences|review|permissions|learning-status)|knowledge-permissions|tasks/[0-9a-f-]+/(sources|proposals)|proposals/[0-9a-f-]+(/(approve|undo))?)|/bridge/(persona|memory-learning(/[0-9a-f-]+)?|memories(/[0-9a-f-]+|/context(/validate)?)?|knowledge-context(/validate)?))(\?.*)?', str(url)):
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
