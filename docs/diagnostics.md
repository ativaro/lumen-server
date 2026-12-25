# Independent diagnostics

Authorised draft: `lumen-unabhaengige-diagnose.html`, 2026-11-16.
Server starting point: `06be380d`, installed product `cfa33636`.
Desktop starting point: `e94c7a41`; Mobile: `22969a6a`.

## Contract

- The diagnostic process runs in Rust outside the normal API/worker start.
  It needs neither a language model nor a working Lumen sign-in or
  app database. Its own access is separate from the normal app access.
- Desktop and Mobile keep a local entry point. The browser view is
  delivered independently of the app. Without a locally available view or
  a reachable delivery path, a new browser visit cannot load offline.
- Check steps provide a source, a time and a limited statement. `passed`,
  `failed`, `unavailable` and `skipped` are different. Process running,
  operational readiness and an actual user flow are different pieces of evidence.
- An unreachable host provides no invented container/database state.
  Missing setup or permission blocks the action concerned.
- Server targets come only from protected operator configuration.
  Requests may not freely choose URLs, commands, containers or namespaces.
- Restarts need a short-lived plan bound to target and scope,
  a fresh check of running work and an explicit confirmation. With an unknown
  work state or no safe interruption, there is no restart.
- No personal content, keys or raw logs in the report. No
  language model calls by the technical check. No data migration.

## Acceptance

1. The service starts without the environment variables of the normal Lumen backend.
2. Missing AI prevents neither the basic check nor the report.
3. With the API missing, the diagnostic interface and independent runtime data are still provided.
4. With an unreachable host, dependent checks stay unknown.
5. Foreign origins, invalid sessions and altered plans are rejected.
6. Missing rights, active work and competing operations block restarts.
7. Actual failures and recovery are tested in an isolated environment.
8. Check Panorama, narrow views, keyboard, native entry points and error paths.
9. Record source, check, installation and remaining limits separately in the existing
   acceptance record.

## Running the current test build

The native backend build contains the CLI entry point. The interface is built
separately: `npm --prefix web run build:diagnostics`. Only `web/dist-recovery/` is needed as
static web content; do not copy app data or models.

`lumen-backend diagnostics init PRIVATE_DIR HTTPS_DIAGNOSTICS_ORIGIN LUMEN_ORIGIN`
creates a new configuration and `operator.key` (0600) in an absolute,
private directory. Existing configurations are not
overwritten. The key belongs neither in chat nor in a URL or browser storage.
Put the web content into the configured `assets` directory. Then start
`lumen-backend diagnostics serve PRIVATE_DIR` as its own service,
outside the normal API/worker container and its start dependencies.
The default listener is only on `127.0.0.1:8095`. A separate HTTPS origin
needs the existing protected reverse proxy; do not expose the internal HTTP port
publicly. For isolated local tests, a loopback HTTP origin is
allowed.

Optional: `api_origin` is the internal origin for `/readyz`; without it, the
service checks the limited public `/api/status`. `kubernetes` contains only the
fixed fields `origin`, `namespace`, `app_pod`, `database_pod`, `containers`,
`token_file` and `ca_file`. Its own ServiceAccount grant may read only the two
named pods. `database_url_file` points to a private separate
connection with only the CONNECT right, without access to user tables.
Do not use an app owner or superuser access for it. These sources are
optional; their failure must not prevent sign-in or the interface.

The normal Settings view gets the separate origin from
`LUMEN_DIAGNOSTICS_ORIGIN`; it must use HTTPS and differ from the app origin.
Desktop and Mobile also offer a locally rendered view and
an explicit link to their own diagnostic access without server sign-in.

The Helm option `diagnostics.enabled` sets up its own Deployment,
ServiceAccount and HTTPS Ingress for this. `diagnostics.origin` and
`diagnostics.existingSecret` are required. The service gets only
its own configuration, its short-lived Kubernetes access and static
web files from the verified web image, no app volumes or app credentials.
The web image keeps these files outside its public `/srv` directory.
The Role allows only GET on the two configured pods. When the normal app is stopped,
this separate service is neither scaled nor routed through the app's Ingress.

## Implementation still open

This state is read-only diagnostics, not a finished repair function.
A restart actuator is not implemented. The existing maintenance marker
does not stop workers that are already running throughout; therefore no restart
approval may be built on it yet. The proof of safe interruption, real
container failure tests and the storage check are still open. The native entry points are tested, but not published
as a desktop update or TestFlight version. Current results
are only in the existing `acceptance.md` of the development root.
