# Lumen app diagnostics

`lumen_app_diagnose(app)` is a read-only assistant tool, discovered through
`lumen_server_tools` and invoked through `lumen_server_read`. The same function
serves server conversations. `app` is one of the app ids in `server/lumen_about.json` that carry a `diagnose`
entry (the same list the web navigation and `lumen_about` use); there are no identity,
filesystem, URL, repair or credential arguments. Current task audience and
device grants apply, including a fresh check for the selected app.

Results contain timestamped checks, not an overall promise that the app works:

- Session and database: current authentication and a completed bounded query.
- Worker: last heartbeat must be less than 30 seconds old (normal interval 2 s).
- Storage: assignment and recorded budget exhaustion only. Last checked date
  is historical; network connectivity, free physical capacity and write access
  are **not checked**. No storage objects or directories are created.
- Text engine: only this account's configured model, without returning its
  name, keys or address. No inference, provider request or engine process starts.
- Audio: existing fixed binary/model size checks. Inference, model integrity
  and container resource sufficiency are not proven by this result.

No file/note/message contents, host paths, service URLs, credentials or other
account settings are returned. Missing prerequisites are facts for the LLM;
repairs and downloads remain separate authorized actions. There are no keyword
filters or app-specific troubleshooting conversations.

Desktop entry points use the authenticated paired `/bridge/me` identity and
current app grants. Panel refreshes use the existing asynchronous helper;
Files probes off its GUI thread every five seconds and refreshes its places only
when grants change. Disconnection, denied identity or failed probes hide server
entries. Local apps and existing offline folders remain available; open tabs,
files and drafts are not closed. Visibility is not authorization: app sessions
and operations retain their independent server checks.
