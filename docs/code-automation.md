# Lumen Code & Automation

Open **Code & Automation → Meine Sammlung**. Create a small app, reusable tool, automation or code entry. Search and filters stay in place when returning from a detail. Projects are optional associations and never grant access to their contents.

A tool saves an instruction and starts a fresh existing Lumen task for each new input. **Als Werkzeug speichern** in a conversation creates an editable draft; private attachments, service permissions and history are not copied. Select the sources needed for each run. Existing task status, cancellation, approval and changes remain in the task view.

For a small app, describe its inputs and results, start creation, then use **App aus Auftrag übernehmen** after successful completion. The app opens with its own script support inside an opaque sandbox. Network requests, outside navigation, parent access and ambient storage are blocked. The UI keeps Lumen's normal CSP; the authenticated document endpoint adds its own CSP sandbox. Native desktop previews use the same nested document policy.

Automations can use the current typed v3 block-run path with explicit sources,
conditions, results and manual/scheduled starts. Saving invalidates the tested
revision and pauses activation; a successful test is required before automatic
starts. Existing routine-linked entries retain their compatible path. Archiving
pauses the linked automation; restoring does not activate it. See
[current block-run contract](code-automation-v3.md).

**Als Vorlage weitergeben** shows the exact portable JSON before download. Import creates a separate draft. The versioned template contains the instruction and app HTML; it excludes source/project/service/task IDs, local directories, grants and schedules. Review authored text too: a user-written instruction can itself contain personal information.

Current Desktop Code opens the shared server app; this is not a second native
collection with automatic synchronization. Mobile has its own bounded catalogue
and preview, with device-grant restrictions documented in [mobile access](mobile-access.md).

## API

Session and CSRF requirements match existing APIs. The table uses account RLS; a project association is checked separately. `GET /api/code-library` accepts query, kind, project_id, favorite, archived, attention, sort and offset. Pages contain at most 100 metadata records and a next offset; app HTML is fetched only in details.

- `POST /api/code-library`, `GET /api/code-library/{id}`, `PUT /api/code-library/{id}`: create/read/edit; edits require the current revision and cannot change kind.
- `POST /api/code-library/from-task/{task}`: own editable tool draft from an accessible task.
- `GET /api/code-library/{id}/template`, `POST /api/code-library/import`: portable definition only.
- `POST /api/code-library/{id}/runs`: instruction plus new input/sources, an existing target and a stable idempotency_key; retries reuse the same task, changed payloads conflict.
- `POST /api/code-library/{id}/app-result`: adopt a completed HTML result with the current entry revision.
- `GET /api/code-library/{id}/preview`: authorized document URL; `/{id}/document` serves only the isolated app document with no-store and sandbox headers.

Additive migration `109_code_library.sql` retains existing data. Rolling back application files/images leaves the collection table and definitions intact. Deployment must update the mounted Caddy policy as well as the web image; the Talos release includes separate scoped overlay patches and rollback records.

## Historical validation and release (16.10.2026)

11 native persistence/execution/Qt/installer checks; 14 focused backend catalog/project checks; actual browser human paths, ten responsive layouts and a production-header isolation test in German and English. Four old native room tests and eight old backend workspace-contract tests fail identically on the unchanged published base; they are recorded separately from this feature's acceptance. Release-specific live proofs and rollback records are in `~/.local/state/lumen-cluster/releases/20261016-code-automation/`.

The scoped candidate is installed on staging and production. Ollama Cloud `ollama/deepseek-v4.1-flash` completed a real app-generation task in the synthetic staging account; the adopted HTML counter worked in the browser. The temporary provider configuration was restored exactly. All eight desktop simulator scenarios pass. Production verification matched 228 source files per API/worker container and 16 HTTPS assets, checked private-route authorization and RLS, and confirmed protected existing data hashes are unchanged. No sample definitions were seeded. Encrypted database backup readback, restore listings and scoped image/config rollback records are retained.
