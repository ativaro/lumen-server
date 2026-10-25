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

## Code studio: build an app with OpenCode

Open a **Code** entry to develop an app in a conversation beside its private
preview. Existing tools, automations and routines remain in the collection;
previous small-app entries retain their compatible editor.

1. Begin with an empty app or import up to 256 UTF-8 text files (512 KiB each,
   8 MiB total). The configured server Code storage and model connection are
   required; this does not clone a Git repository or install packages.
2. Choose **Planen** for read-only advice or **Bauen** for a private candidate.
   The paperclip selects Notes, Drive or conversation material through the
   ordinary source readers. Selection is building context, not an app grant.
3. Try the preview, select an element for the next request, inspect files and
   the actual cumulative diff. A follow-up uses the visible unadopted candidate
   as its seed. Until that candidate has loaded, sending stays disabled.
4. Review the actual check status and explicitly adopt the candidate. When
   automatic tests were not run, adoption requires acknowledgement. A preview
   or a saved text expectation does not establish full app correctness.
5. Publish the adopted head privately under **Meine Apps**. Adoption and app
   publication are separate operations. Previous app versions can be loaded
   as a new private candidate, reviewed, adopted and published again; loading
   a version never silently replaces the current app.

The supported preview is a self-contained `index.html` with inline CSS and
JavaScript. Both direct and embedded previews use the existing opaque nested
sandbox: no external network, parent access, ambient storage, arbitrary shell,
package installation or backend hosting. The app keeps its own HTML styling.

The **Lumen** host panel copies only a chosen source into a chosen text field.
Review the result before creating a new Notes note; the note starts with AI
access disabled. Alternatively review a task title, target project and future
time to create a project task with a personal reminder. These writes use the
current app revision and explicit operation identities; a retry does not
duplicate a result. Task and reminder are committed together. The sandbox
receives neither credentials nor general Lumen API access. Original device,
source and project permissions continue to apply.

Unsent text, selected material, mode and selected element remain per project
during navigation in the current open collection. They are not a server-side
autosave. After a failed candidate read, explicitly reload it or choose to
continue from the saved head; neither action adopts unread changes.

## API

Session and CSRF requirements match existing APIs. The table uses account RLS; a project association is checked separately. `GET /api/code-library` accepts query, kind, project_id, favorite, archived, attention, sort and offset. Pages contain at most 100 metadata records and a next offset; app HTML is fetched only in details.

- `POST /api/code-library`, `GET /api/code-library/{id}`, `PUT /api/code-library/{id}`: create/read/edit; edits require the current revision and cannot change kind.
- `POST /api/code-library/from-task/{task}`: own editable tool draft from an accessible task.
- `GET /api/code-library/{id}/template`, `POST /api/code-library/import`: portable definition only.
- `POST /api/code-library/{id}/runs`: instruction plus new input/sources, an existing target and a stable idempotency_key; retries reuse the same task, changed payloads conflict.
- `POST /api/code-library/{id}/app-result`: adopt a completed HTML result with the current entry revision.
- `GET /api/code-library/{id}/preview`: authorized document URL; `/{id}/document` serves only the isolated app document with no-store and sandbox headers.
- Code entries: `/{id}/sources`, `/{id}/coding-runs`, `/{id}/coding-runs/{run}/apply`, `/{id}/source-drafts` retain the existing file/run authority. New runs pin `mode`, optional `seed_run_id` and selected `attachments`; plan runs cannot prepare or apply changes.
- `GET /api/code-library/{id}/code-document`: exact entry/head/hash or candidate pin, an isolated document only.
- `GET /api/code-library/{id}/published-app`, `POST /api/code-library/{id}/publish-app`: private app mapping and explicit publication of the adopted head with app revision CAS.
- App entries: `/{id}/app-source`, `/{id}/app-note`, `/{id}/app-reminder`, `/{id}/app-tests`, `/{id}/app-versions` mediate the reviewed host operations. Scoped Desktop/Mobile route allowlists apply separately; these routes do not grant general Notes or Projects access.

Migration `160_code_project_run_mode.sql` adds immutable mode/seed fields and
extends source proof binding while retaining the byte fingerprint of previous
empty build requests. Earlier ownership migrations remain prerequisites. An
image rollback does not delete Code files, apps or version history; follow the
release's database backup and compatible image rollback record.

Additive migration `109_code_library.sql` retains existing data. Rolling back application files/images leaves the collection table and definitions intact. Deployment must update the mounted Caddy policy as well as the web image; the Talos release includes separate scoped overlay patches and rollback records.

## Historical validation and release (16.10.2026)

11 native persistence/execution/Qt/installer checks; 14 focused backend catalog/project checks; actual browser human paths, ten responsive layouts and a production-header isolation test in German and English. Four old native room tests and eight old backend workspace-contract tests fail identically on the unchanged published base; they are recorded separately from this feature's acceptance. Release-specific live proofs and rollback records are in `~/.local/state/lumen-cluster/releases/20261016-code-automation/`.

The scoped candidate is installed on staging and production. Ollama Cloud `ollama/deepseek-v4.1-flash` completed a real app-generation task in the synthetic staging account; the adopted HTML counter worked in the browser. The temporary provider configuration was restored exactly. All eight desktop simulator scenarios pass. Production verification matched 228 source files per API/worker container and 16 HTTPS assets, checked private-route authorization and RLS, and confirmed protected existing data hashes are unchanged. No sample definitions were seeded. Encrypted database backup readback, restore listings and scoped image/config rollback records are retained.
