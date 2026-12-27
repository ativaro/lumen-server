# Service access — contract and usage

This is delegated server access, not a personal browser password vault.
The operator of the host can reach service access that is decryptable on the server side.
The UI must name this clearly at the approval. Use your own restricted service tokens.
Never take over KDBX master passwords or desktop vaults automatically.

Boundaries: browser → authenticated API; encrypted database → broker;
MCP/model → permitted operation reference; broker → one explicitly admitted
HTTPS target. User and internal storage assignment are part of the encrypted content;
no global workspace choice arises from it.
No secret field in the reading API/MCP schema and no request bodies in logs.

- Service origins are approved by an administrator under Settings → Service access; alternatively on the host with `LUMEN_SERVICE_ORIGINS`.
  The same list holds the SSH targets of the [Infrastructure](infrastructure.md) app as `ssh://address:port`; the same address rules apply to them, they approve no service access.
  Requests accept only HTTPS, no URL credentials/proxies/cookies. Only a
  reading call (GET/HEAD) follows redirects, at most three and each to the same origin (scheme, host, port).
  DNS is checked per request; loopback, link-local, multicast and unspecified
  targets are blocked. The connection goes to the checked address,
  TLS still checks the original host name.
- Every operation has a fixed HTTP path and method; no free URL or
  auth headers set freely by the model. Generic Bearer/API key/ID+Secret
  headers or a sign-in before the call ([below](#sign-in-with-an-application-id-and-secret)), no BookStack special case. Responses limited to 1 MiB and 15 seconds of read time; a changing
  call accepts only JSON. If a reading call does not answer with JSON (for example with a start or
  sign-in page) or with a redirect that it does not follow, it comes back as `{"page":{…}}`:
  media type, headers `Server`/`Location`, title, generator and the beginning of the visible text without
  scripts, as foreign data; a longer page ends after 1 MiB (`cut`). Known
  access values including common encodings are blacked out before return.
  This is no general detection of arbitrary secrets in foreign content;
  allow only trustworthy service endpoints suitable for this.
- Default: locked after API restart; approval in RAM for 15 minutes.
  Permanent always-on access is an explicit, encrypted stored
  opt-in per service. Revocation and version change are checked before every request.
- GET may read after service approval. Changes create an immutable
  preview; you permit each single one in the browser. At most one execution;
  unclear transport aborts are marked as unclear and never automatically
  sent again. No success message merely because a request was started.
- A request that certainly never went out (the service took no connection, the access could not be used)
  has not “unclear” but failed: it says why (`lumen_not_sent`), and the same change may be proposed again,
  in the same task too.
- Devices get their own capability “Service access”, switched off by default.
  Existing connections do not get it automatically.

Acceptance cases before using real tokens: foreign user/foreign project, changed
revision, revocation, restart/unlock, competing permission, redirect,
DNS rebinding/metadata target, invalid certificate, secret echo, size limit and
transport abort. Tests use only synthetic access values and local
controlled HTTPS fixtures.

## Sign in with an application ID and secret

Some services (cloud directories, device management, many specialist services) take no fixed key: an application
signs in first and gets a token that soon expires (OAuth 2.0 “client credentials”). For such a service choose
“Application ID + secret” and enter the ID, the secret, the **sign-in address** (the token endpoint, as a full
`https` address) and, if the service requires one, a scope. Before a call Lumen fetches a token there and sends it
as a bearer token. There is no code per provider.

- The sign-in address needs the same approval as the service target, and it is checked wherever that one is.
  While it is missing, the form says so, and an administrator allows it there. No redirect is followed. A
  certificate held fast for a system counts only for a sign-in on that system itself.
- The secret goes in the form; a sign-in that answers `invalid_client` gets it once more as Basic.
- A token is kept in memory only, until shortly before it expires; one without a stated end is used once. Calls
  that arrive together share one sign-in. After a 401 of the service it is forgotten: a read is tried once more
  with a new one, a change never. It is also forgotten where a call went out and no readable answer came back.
- The token is blacked out of answers like the stored key; neither the model nor the page sees it. The application
  ID is no secret and stays readable.
- A sign-in that is refused, unreachable, unreadable or not allowed leaves the request **failed** with that reason:
  nothing reached the service.

## Change an access

Settings → Service access → expand the access → “Change access”. In the infrastructure, “Change in service
access” on the system leads directly there. An empty token field keeps the stored token; it
and the text before it are never shown, “As before” leaves the send mode as it is. For another
address, the token, a stored text before it and an ID must be entered again, and as long as a system of the infrastructure uses the access,
the address cannot be changed. The same holds for a sign-in: the stored secret and application ID go only to the
sign-in address they were entered for, so another one asks for both. A change without a new token does not unlock a locked access.

**Check before saving** (`check`). A changed key is tried with the first reading action and the
retained certificate. If the service refuses it (401/403), does not answer or cannot be checked,
the previous one stays stored until the person chooses “Save anyway”. A
sign-in page or another status is saved and reported as not confirmed. Under emergency stop and
with a locked system, nothing is sent.

**What was permitted stays** (`keep`). With the same address (and sign-in address), the same actions and the same permanent use,
the access keeps its version: tasks and routines, waiting requests and the event input continue
to apply. If one of these changes, a new version is created as before. Findings, tasks and permissions
of the infrastructure are attached to the system and stay in any case.

## Usage and limits

Settings → Service access → Connect service. First the exact HTTPS target,
then choose Bearer, a header of your own, token ID/secret or application ID + secret, and fixed operations. A header of your own
has any name (except those that the request itself sets or that control the
connection, for example `Host`, `Accept` or `Content-Length`) and, if you wish, a text that
stands unchanged before the token, for example `Token ` or `…APIToken=USER!ID=`. It is
part of the encrypted access and, like the token, is never returned. Without the
always-on selection, the approval applies for 15 minutes; after an API restart it is locked.
Write requests appear under “Service requests” with target and content.
HTTP 202 only means “accepted by the service”, not the completion of the external work.
Device MCP additionally needs the new capability `services`; older devices
do not get it automatically. `lumen_service_catalogue` and `lumen_service_call`
contain no authentication arguments and cannot permit writing. Nobody watches through the device access
(every program on the computer can hold it): `lumen_service_call` continues to read, a changing
operation no longer asks for permission in the browser either, but is refused with the path to the server
([Lumen acts](acts.md#the-paired-mcp-access-outside-a-task-02122026)).

The dedicated Fernet key is stored with mode 0600 under `/service-keys/key`
in its own Compose volume. The engine sandbox gets no file access to it.
The normal app/desktop backup volume does not contain this key. Only the
operator-run encrypted **full backup** includes the key volume
separately; on a total loss it must be restored together with the database.
Without the matching key, stored access is locked instead of
continuing to work with a wrong assignment. Old recovery packages from before this
function remain restorable and do not yet contain any service access.

Checked: owner binding, revision, restart, explicit always-on access,
key loss/restore, encrypted assignment, parallel approvals,
revocation per device, real TLS verification, redirect defense, secret echo,
response size and slow transfer. Only synthetic test access used.
Web form/write preview/HTTP 202 display checked in German and English at
390/768/1440 px. Backend validation errors do not reflect form data.

The [Infrastructure](infrastructure.md) app uses a service access for systems with
a web interface: its task sends, through the same sender, only `GET` and `HEAD` with paths that
appear literally in a guide approved by the owner, instead of the fixed operations of the
service access; only with “Allow automatic use after server restart”.

Web and approved desktop MCP can pass explicitly chosen services to
server tasks. Routines read from
their selected service sources; a change waits on a card for the person, as in any task. IMAP/SMTP/CalDAV are their own protocols and are not
presented as arbitrary HTTP operations. The now existing personal [browser vault](vault-web.md) and
[delegated Vault MCP access](vault-mcp-sessions.md) have their own approval and
key contracts; they are not automatically taken over as stored service access.

## Tasks and routines with services

A task receives at most five explicitly selected service references including revision. Only
access approved as always-on is usable in the server run. Such a task is an ordinary
run ([Tools](assistant-tools.md)): the model calls tools, among them `lumen_service_read`
(list the services with their fixed operations, execute a reading operation) and
`lumen_service_propose` (propose a change). It receives neither keys nor free network or
file tools; every call goes to the fixed address of the access, one request at a time. A revoked access or one in a new version is no longer used: the call is
refused (what produces a new version is described under “Change an access”).

A change is listed as a request under “Service requests” before anything is sent, and the run
waits for the person (“Waiting for permission”; the request stays open until they decide, and counts as
refused after seven days without an answer). Only their permission in the browser sends it, exactly once; the permission
additionally checks task, generation and abort, and the execution result and renewed queue delivery are
committed together. After that the run continues in the same session and learns what the person
decided and what the service answered. A Stop while the service is answering keeps that answer, for
what was sent is done. If the access was changed or withdrawn meanwhile, the answer is not kept, and
the request and the run say so. A refusal sends nothing, the same change is not
proposed again in the same task, and unclear stays unclear: after a restart nothing triggers a
repetition of the external change.

A run without a viewer (routine, schedule, event, wake-up; `tasks.watched`) does the same: its change waits for
the person like any other, and nothing is sent before she allows it. A wake-up keeps the services of the run that
set its task. If such a run has read private things of the person and foreign things, it reads from no service
anymore (`acts::exposed`); a change still waits for her, who sees it first. Proactive services
are not automatically approved for other tasks. Like every run without a viewer, it speaks
proactively with `lumen_notification_send`: the person's setting and their quiet time apply.

Backend acceptance uses prescribed model answers and real PostgreSQL transactions
(`tests/test_service_tools.py`, `tests/test_service_tasks.py`). A run with a real model over
an artificial service is still pending for the native path; model and provider remain a boundary that
the tool tests do not remove.

## Your own model providers

Under Settings → AI and models, administrators permit an own HTTPS provider address
directly where it is refused. Under Advanced there they can permit one for others and
block it again. Only the origin is transmitted for this, no API key. Provider and service approvals are separate;
permitting an API does not automatically make it a model provider. Blocking
prevents new engine requests and aborts running requests at the next
status query. Content already sent to the provider cannot be
fetched back. `LUMEN_PROVIDER_ORIGINS` set on the host side stay managed there.
When the address changes, the form clears newly entered credentials.

## Limits of model checking

The model is no guarantee of correct task completion. The service history and the stored request
remain the verifiable source for what was actually executed. No claim that arbitrary
natural tasks work reliably with every provider.
