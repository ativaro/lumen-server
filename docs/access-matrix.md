# Authorization verification matrix

All API tests use generated accounts and synthetic content. `test_access_matrix.py` exercises the same private IDs as owner, unrelated user and unrelated server administrator. An administrator has operational rights, never implicit access to another person's resources.

| Boundary | Runnable coverage |
|---|---|
| Notes, Files download/preview/versions, task/history, mounted sources | `test_access_matrix.py`, `test_sources.py` |
| Account search, events, conversations, routines and resource list endpoints | `test_access_matrix.py`, `test_boundaries.py` |
| Private device/MCP task and artifact, confirmed memory | `test_device_capabilities.py`, `test_access_matrix.py` |
| Backup token vs device token, repository identity, recovery expiry/revocation | `test_backup_recovery.py` |
| Reader write denial and removed member | `test_documents.py`, `test_identity.py`, `test_boundaries.py` |
| Disabled user during a running task and offline device | `test_access_matrix.py` |
| Live stream after logout/revocation | `test_artifacts_events.py` |
| Concurrent RLS identities and missing context | `test_identity.py`, `test_artifacts_events.py` |
| Quotas, concurrent submissions, fairness across users in actual worker | `test_task_quotas.py`, `test_queue_process.py` |
| Separate real engine sessions and credentials, kernel boundaries | `cargo test engine_process`, `test_rust_isolate.py`, `test_sandbox.py` |
| Server updates: admin-only, CSRF-protected bridge, no arbitrary commands or Docker socket in apps | `test_rust_server_updates.py`, `cargo test --manifest-path updater/Cargo.toml` |

New resource types must join this matrix. Ordinary limits: 20 pending tasks per person, 100 per historical internal ACL/storage binding and 100 submissions per person/hour. Matching idempotency retries consume no additional slot. The dispatcher admits at most one queued/running delivery per person, so one user's long task cannot take both worker slots. Automated routines additionally have their own 24/day budget.

## Household

People with read access see accessible entries and record references; editors and managers may
save and archive with a revision check. The runtime role has no right to delete.
MCP needs `household` separately, also for creating or activating a
deadline routine; additional file links need `artifacts`.
The capability is off by default and is shown on the web and in native pairing.
After acceptance, tasks and routines are bound to the user like existing server tasks;
revoking a device blocks new tool calls and does not automatically pause server routines
the user has already set up. Revoking an account or a resource blocks
execution. File content still follows the separate artifact and file rights.
