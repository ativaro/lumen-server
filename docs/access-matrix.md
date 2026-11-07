# Authorization verification matrix

All API tests use generated accounts and synthetic content. `test_access_matrix.py` exercises the same private IDs as owner, unrelated user and unrelated server administrator. An administrator has operational rights, never implicit access to another person's resources.

| Boundary | Runnable coverage |
|---|---|
| Notes, Files download/preview/versions, task/history, mounted sources | `test_access_matrix.py`, `test_sources.py` |
| Account search, events, conversations, routines and resource list endpoints | `test_access_matrix.py`, `test_boundaries.py` |
| Private device/MCP task and artifact, confirmed memory | `test_device_capabilities.py`, `test_access_matrix.py`, `scripts/check_workflow_live.py` |
| Backup token vs device token, repository identity, recovery expiry/revocation | `test_backup_recovery.py`, `scripts/check_vault_desktop.py` |
| Reader write denial and removed member | `test_documents.py`, `test_identity.py`, `test_boundaries.py` |
| Disabled user during a running task and offline device | `test_access_matrix.py` |
| Live stream after logout/revocation | `test_artifacts_events.py` |
| Concurrent RLS identities and missing context | `test_identity.py`, `test_artifacts_events.py` |
| Quotas, concurrent submissions, fairness across users in actual worker | `test_task_quotas.py`, `test_queue_process.py` |
| Separate real engine sessions and credentials, kernel boundaries | `scripts/check_engine_isolation.py`, `test_sandbox.py` |
| Server updates: admin-only, CSRF-protected bridge, no arbitrary commands or Docker socket in apps | `test_server_updates.py`, `cargo test --manifest-path updater/Cargo.toml` |

New resource types must join this matrix. Ordinary limits: 20 pending tasks per person, 100 per historical internal ACL/storage binding and 100 submissions per person/hour. Matching idempotency retries consume no additional slot. The dispatcher admits at most one queued/running delivery per person, so one user's long task cannot take both worker slots. Automated routines additionally have their own 24/day budget.

## Haushalt

Leseberechtigte sehen zugängliche Einträge/Belegreferenzen; Bearbeiter und Verwalter dürfen
revisionsgeprüft speichern/archivieren. Kein Löschrecht für die Runtime-Rolle.
MCP benötigt separat `household`, auch für das Erstellen/Aktivieren einer
Fristenroutine; zusätzliche Dateiverknüpfungen benötigen `artifacts`.
Die Fähigkeit ist standardmäßig aus und wird im Web sowie nativen Pairing gezeigt.
Nach Annahme sind Aufträge/Routinen wie bestehende Serveraufträge benutzergebunden;
Gerätewiderruf sperrt neue Werkzeugaufrufe, pausiert nicht automatisch bereits
vom Benutzer eingerichtete Serverroutinen. Konto-/Ressourcenwiderruf blockiert die
Ausführung. Dateiinhalt folgt weiterhin den separaten Artefakt-/Dateirechten.
