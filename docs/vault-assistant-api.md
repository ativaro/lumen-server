# Vault assistant request listing

`GET /api/vault/assistant/requests` keeps its existing account-authenticated
response by default: up to 50 newest requests, including `result` and computed
`expired`, restricted to entries still visible in current published catalogues.

Two optional query parameters provide a smaller polling response:

- `scope=personal` or `scope=shared/<lowercase UUID>` uses the same scope validator
  as the catalogue endpoint. It filters both catalogue and request SQL before the
  50-row limit. An unknown, revoked or stale scope exposes no request records.
- `summary=true` selects every existing request column except `result`, plus
  `expired`. Results are omitted in the SQL projection, so large stored result
  bodies are not loaded or serialized. Omission is not a null result. Metadata and
  the exact proposed action/reason remain present; this is not a secret-free
  response guarantee. `summary=false` preserves the full response.

Example: `GET /api/vault/assistant/requests?scope=personal&summary=true`.
Account isolation, current catalogue visibility, expiry and timeout-state handling
remain in force. This is an optional list response only: request status at
`GET /api/vault/assistant/requests/{id}`, approval, execution and consent are
unchanged. Existing calls without query parameters keep their previous shape.
