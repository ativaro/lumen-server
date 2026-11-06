# Rust backend — R03 foundation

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
standard-library notices from the pinned compiler. R04 adds identity/RLS before
R05 owns any Drive routes. SQLx/Reqwest are not installed ahead of their use.

Design references checked 2026-11-06:
- [Axum 0.8.9](https://docs.rs/axum/0.8.9/axum/)
- [Tokio shutdown](https://tokio.rs/tokio/topics/shutdown)
- [Cargo locked builds](https://doc.rust-lang.org/cargo/commands/cargo-fetch.html)
- [RustSec advisory checking](https://rustsec.org/)

R03 release integration and rollback qualification remain recorded in
`../tasks/todo.md`. Passing a process test does not authorize replacing the
current Python API with this foundation.
