# Rust backend — R04 identity and RLS foundation

This Linux package currently owns **no user route and no queue job**. The `api`
and `worker` modes only expose `GET /readyz` (204) and handle shutdown. All other
paths return 404; there is no Python forwarding or fallback. Readiness currently
means this foundation process is running, not that any business capability exists.

```
cargo fmt --manifest-path rust/Cargo.toml --check
cargo clippy --locked --manifest-path rust/Cargo.toml --all-targets -- -D warnings
cargo test --locked --manifest-path rust/Cargo.toml
cargo run --locked --manifest-path rust/Cargo.toml -- api
```

`LUMEN_RUST_LISTEN` defaults to `127.0.0.1:8090`. The container listens internally
on port 8090 and runs as UID/GID 10001. Tests and development must publish it only
on loopback. No database, model or provider credentials are required. SIGINT and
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

The fixed identity queries are the only privileged operations. Session, user,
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
policy or delegated cross-app proof. Those policies move with each route (R05
onward); this library is not a router or a complete port of desktop/mobile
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

Design references checked 2026-11-06:
- [Axum 0.8.9](https://docs.rs/axum/0.8.9/axum/)
- [Tokio shutdown](https://tokio.rs/tokio/topics/shutdown)
- [Cargo locked builds](https://doc.rust-lang.org/cargo/commands/cargo-fetch.html)
- [RustSec advisory checking](https://rustsec.org/)

R03 release integration and rollback qualification remain recorded in
`../tasks/todo.md`. Passing a process test does not authorize replacing the
current Python API with this foundation.
