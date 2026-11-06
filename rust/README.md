# Rust backend — R05 read-route qualification in progress

This Linux package implements thirteen of the fifteen R05 read routes for local
qualification. **Production ownership remains with Python** until the complete
Drive read contract and R06 gates pass. There is no Python forwarding or fallback
inside Rust. Unimplemented paths return 404; no queue job has moved.

Implemented GET routes: `/api/me`, `/api/drive/browse`, `/api/drive/inventory`,
`/api/files`, `/api/file-folders`, `/api/file-destinations`, `/api/files-storage`,
`/bridge/drive/inventory`, `/bridge/drive/search`, and `/api/files/{identity}`
with `/access`, `/activity` and `/versions`. The two remaining routes are
web/native file content. Do not
route `/api/*` or the entire Drive area to this candidate.

```
cargo fmt --manifest-path rust/Cargo.toml --check
cargo clippy --locked --manifest-path rust/Cargo.toml --all-targets -- -D warnings
cargo test --locked --manifest-path rust/Cargo.toml
# api needs the existing isolated test DB URL and origin in its environment
cargo run --locked --manifest-path rust/Cargo.toml -- api
```

`LUMEN_RUST_LISTEN` defaults to `127.0.0.1:8090`. The container listens internally
on port 8090 and runs as UID/GID 10001. Tests and development must publish it only
on loopback. API requires `LUMEN_DATABASE_URL` and `LUMEN_ORIGIN`; `/readyz` checks
the real database with a one-second bound. Worker mode still reports only process
readiness and needs no credentials. No model/provider is contacted. SIGINT and
SIGTERM stop accepting work and allow at most ten seconds to drain; a forced
expiry exits nonzero. There are no child processes or background jobs yet.

Axum 0.8.9 and Tokio 1.54.1 are exact dependencies; Cargo.lock binds transitives.
The Docker build pins Rust 1.99.1 and Debian by image digest. It starts from a
clean base and does not inherit the Python API image. Rust dependency notice
texts and their lock hash are in `../licenses/rust/manifest.json`; the build adds
standard-library notices from the pinned compiler. The R04 library now uses SQLx
0.9.0 (PostgreSQL/Tokio/rustls only), SHA-256, constant-time CSRF comparison and
UUIDs. Optional MySQL/SQLite/macros appear in Cargo's lock/metadata inventory but
are not compiled. Reqwest is not installed ahead of its use.

## Request boundary

`access::Database` owns a private pool (at most eight connections, two seconds
to acquire). `begin` validates the existing `lumen_session` cookie against the
Python-issued session rows, rejects unsafe requests without the configured
Origin and CSRF, and verifies live device/account/app/origin/revision bindings.
Device sessions never inherit administration rights. No passwords, refresh,
pairing, login or second-factor flow has moved; no schema/data migration exists.

Privileged operations are fixed identity queries, the actor-bound backup-size
aggregate, a visible Code result's project membership lock, and name resolution
for RLS-visible file members/share recipients. None accepts arbitrary SQL or a
caller-selected actor. They restore `lumen_app` before returning; failures roll
back the request. Backup paths, device keys and a global user directory are never
returned.
Session, user,
device and desktop-proof rows stay locked until the request commits or drops;
revocation serializes with that transaction. Expiry is checked again after lock
waits. Only then does the connection switch to `SET LOCAL ROLE lumen_app` and a
transaction-local `lumen.user_id`. The role must be non-owner, non-login, neither
superuser nor RLS-bypass. A dropped transaction rolls back. Pool return resets
role/settings and rejects connections that retain an actor. Statements are
bounded to five seconds, lock waits to two, idle transactions to fifteen.
Close/drop the transaction before unrelated provider/network work.

`Scope::Profile` is exclusively the identity/logout boundary. `Scope::Area`
checks primary app grants; neither replaces a route's method/object-specific
policy or delegated cross-app proof. `Scope::File` additionally restricts desktop
apps to a confirmed Inbox copy with its live Drive grant. The object reader
checks the Mobile file area and current file/task associations, retains existing
Compose/PDF/Audio/Inbox/Code result policies and validates bound Markdown IDs,
versions, length and SHA-256. Those policies move with each route (R05
onward); the access module is not a complete port of desktop/mobile
allowlists. Do not expose generic SQL or the private pool to handlers. Original
query errors and credentials are not returned or logged by this layer.

`tests/test_rust_access.py` uses the existing disposable-DB runner and real
Python-issued browser/desktop/mobile sessions. It passes a mode-0600 fixture to
the ignored Rust PostgreSQL contract and deletes it afterwards. The explicit
runner is required; a normal `cargo test` alone is **not** a database pass.
It covers A/B/project RLS, 24 concurrent requests, denied writes, CSRF/Origin,
revoked/expired/misbound sessions, device restrictions, row-lock races,
statement/pool timeouts, SQL errors, task cancellation and panic. A one-slot pool
proves cleanup on the *same PostgreSQL backend PID*, not just a fresh socket.

The pinned SQLx source was checked at `sqlx-core/src/transaction.rs` (`Drop` queues
rollback) and `sqlx-core/src/pool/connection.rs` (release callback/error disposal).
Real PostgreSQL tests verify these properties rather than assuming them.

`begin_device` accepts the existing paired-device bearer token exclusively on
bridge routes. It holds user/device revocation fences, checks the requested
capability and records `last_seen`. Cookies cannot substitute for that credential,
and bearer tokens cannot substitute for web sessions. Inventory cursor v3 retains
the exact existing ASCII JSON hash so Python's delta route can consume it.

`tests/test_rust_api.py` compares real Rust HTTP responses with the Python API on
the same isolated fixtures: A/B sharing and revocation, paging, full-text snippets,
literal search characters, destination ownership, aggregate backup isolation,
mobile Photos restrictions and denied desktop app access. API SIGINT/SIGTERM and
safe request logs are checked too. Logs contain only route patterns, random
request IDs, method, status and duration; no query values or credentials.
The separate local browser receipt binds actual web assets and explicit test
route ownership. It is not native device, staging or performance acceptance.

Design references checked 2026-11-06:
- [Axum 0.8.9](https://docs.rs/axum/0.8.9/axum/)
- [Tokio shutdown](https://tokio.rs/tokio/topics/shutdown)
- [Cargo locked builds](https://doc.rust-lang.org/cargo/commands/cargo-fetch.html)
- [RustSec advisory checking](https://rustsec.org/)

R03 release integration and rollback qualification remain recorded in
`../tasks/todo.md`. Passing a process test does not authorize replacing the
current Python API with this candidate. The R03 image is an older foundation;
API image qualification must supply the database and origin for this new source.

`tests/test_rust_files.py` compares all four object-read responses with Python
over real HTTP, including project/shared-file isolation, inherited roles,
Mobile areas, Inbox attachments, Compose/PDF/Audio/Inbox/Code artifacts, changed
source permissions/revisions and share revocation during a PostgreSQL lock wait.
UUID v5 uses SHA-1 only to preserve existing result IDs; byte integrity remains
SHA-256. No storage stream or content-route parity is claimed yet.
