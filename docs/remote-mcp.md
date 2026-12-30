# Personal remote MCP connections

The ordinary Lumen task can use the existing OpenCode MCP tools of a
deliberately connected service. Tool names, descriptions and
schemas come from the service. There is no Home Assistant special path.

After sign-in the connection screen asks the service for its tool list.
Some services publish this list to everyone. Lumen leaves data access marked
as unverified because calling an arbitrary tool could change something.
The apps that know how to read a particular kind of data check it when you
connect the account in the app.

Under Settings → Service access → Remote MCP connections the
user sets up the endpoint and optional authentication headers. The connection
is personal. With the checkbox “I give Lumen ongoing permission to use all service tools
…” (`allow_tools`), it permanently permits all
published tools for one's own tasks, including
requested changes. This is a deliberate service approval, not an
additional single query before every tool. Without the checkbox, only the
person's apps use the connection (Inbox, Calendar, Contacts): it can be
saved and signed in, but a task does not get its tools, and it
cannot be chosen as the house.
A connection that carries a mailbox or a calendar of the person gives, even with
the checkbox, no task its tools and is never the house: tasks use
Lumen's mail and calendar tools for that.
Revoking or deactivating prevents new tasks and further
acceptance of results; external actions already started are not taken back.

Endpoint paths, query and headers stay encrypted with the existing service key.
The API returns only origin, name, revision and status;
editing does not read secrets back either. The server administration can
decrypt service access. A restricted service account is appropriate.

Creating, editing and context approvals run natively (`rust/src/code_targets_mcp.rs`);
`rust/src/tool_remote.rs` chooses the connections of a task. Both use the existing service storage and RLS.

The running task, its generation, the personal assignment, device rights, revision and approved target are proven
for every exchange with a service, where it is relayed (`mcp_tasks::authorize`). A change therefore locks only the
connection it touches: removed, saved again, switched off, Vault release ended, project release withdrawn, or now
carrying a mailbox or a calendar. Nothing more reaches that service, the model reads why, and the run goes on with
its other tools. A call that was already out when its connection changed, or whose line broke, keeps an unclear
receipt, and the model reads that nobody knows whether it was carried out. A run that resumes after a pause is not
offered a connection that it had called before the change.

Project conversations get only connections that were explicitly selected under **Project access**.
The approval applies per connection and project exclusively to
one's own conversations; other project members inherit no service access.
Current editing rights, an active project and, for devices, additionally
`projects` are checked before and during execution. A change to the
project access raises the connection revision and ends running access.
With Vault connections, a new session approval is then required;
renewed approvals keep the selected projects. The IDs are in the
existing encrypted connection configuration, without a new data migration.
Your own Code projects get only the connections explicitly selected under **Code access**.
The stored code task binding and its
current rights decide; project membership alone grants no approval.
In **Plan** mode, no external MCP services are loaded. In **Build**,
OpenCode gets only a short-lived local task access. Permanently stored
endpoints and headers also stay in the connector; the existing Vault MCP transport boundary
checks every target, limits requests/streams and returns no real access values.
For this, the Code sandbox needs only its already approved broker port.

**Background access** chooses your own AI routines explicitly for service calls
without an open chat. In a run that nobody watches, a routine calls tools that the service
has declared as reading in a tool list; any other call waits for the person on a card with its
arguments, and nothing is sent before she allows it ([Lumen acts](acts.md)). If the run has read
private things of the person and foreign things, it reads from no service anymore. The existing
native OpenCode path gets, like every run, the Lumen tools according to the person's rights
([Tools](assistant-tools.md)) and the delegated MCP services; selected note sources and
the structured result/notification system are kept. Revision, activation or explicit manual run, account
and original device approvals are still checked. Routines with fixed
HTTP service sources, project watchers and project-bound executions keep their
previous path; this choice does not silently extend them. Vault requires
a valid session approval here too: expiry stops service access, but neither renews
nor unlocks anything automatically. Chosen context IDs are kept when
renewing. An accepted code/routine task remains durable and is not
cancelled merely by closing the browser or browser logout. A logout
of the approving Vault session, by contrast, ends its secret connector access.

## Programs on your computer

You enter an MCP program that speaks over standard input on your computer in Lumen Desktop under
Server connection → “Programs for Lumen…”. Under Service access you then choose “Program on your computer”. The
connection is an ordinary service: the same rights, project, code and background approvals, records and limits
(120 seconds and 1 MiB per response; the engine waits 130 seconds for this response). It needs no
target admission, because the server does not dial anywhere. Entered
programs run without isolation with your rights; in a conversation that you watch, Lumen uses them without
“Allow once”.

The paired desktop asks outbound for work (`/bridge/programs/poll`, open for up to 25 seconds) and answers
once (`/bridge/programs/reply`), both only with its device access; `GET /api/services/mcp/programs` states what your
own computers offer. The mailbox lives in the memory of the one API (`rust/src/mcp_desktop.rs`); nothing is
stored or repeated. If the computer has not asked for a minute or no longer names the program,
the run gets an error without anything being sent or a record being started; the run and its other connections
continue. A revoked computer is no longer offered to any run. The same name, entered again on the computer, is
a new program and is chosen anew. A program cannot be the house of “Lumen acts”.
`lumen_vault_mcp_status` states whether the computer is currently connected.

The connection is stored as its own kind (`desktop_mcp`, origin `desktop://<device>`), without migration: a release
without programs offers it to no run and shows it under Service access as a blocked access without actions.

### Browser

For Brave or Chrome, Google's `chrome-devtools-mcp` on the running browser is suitable. In the browser, switch on
remote control under `brave://inspect/#remote-debugging` (Chrome: `chrome://inspect/#remote-debugging`) and enter it on the
computer, with your own data folder (`brave://version`, profile path without the last part):

```json
{"brave":{"command":"npx","args":["-y","chrome-devtools-mcp@1.15.0","--autoConnect","--userDataDir=/home/YOU/.config/BraveSoftware/Brave-Browser","--no-usage-statistics","--no-performance-crux","--screenshotFormat=jpeg","--screenshotMaxWidth=1280"]}}
```

`--screenshotFormat=jpeg --screenshotMaxWidth=1280` stay in place: without a limited width, photos become larger than 1 MiB
and are not transferred, and a photo of a tab in the background got no answer in the probe. If the model demands the highest
quality, a photo can still be too large; the computer reports this as an error. The program declares only
a few tools as reading, not reading a page: a routine without a viewer cannot read a page with it. The path
was checked with Brave 1.100.59 without a window; the question in the visible browser was not.

## Known services

“Add connection” first shows the known services with a search field, and below it “Enter another address” (the
form above). A saved, signed-in service shows “Connection saved”. Whoever chooses a
service is guided step by step:

1. A service that runs under your own address asks for it first. `https://` is assumed, and the full endpoint as copied
   from the service is taken too. If its targets are not yet allowed, the server administration allows them there with
   one click; everyone else reads what they have to ask the administration for.
2. Lumen saves the connection with the address and rights of the entry and starts the sign-in. An app's entry
   (mail, calendar, contacts) is saved **without** the checkbox for all tools. Any other entry is a connection for
   tasks: before the sign-in the guide says that Lumen may then use all tools of the service in your tasks, changes
   included, and the connection is saved with that checkbox. An aborted attempt is continued later, not created twice.
3. If the service requires its own identifier, its steps appear one by one, with a link and a copy field, at the end the
   two fields. If an identifier is already stored for the same sign-in point, one click is enough.

For a Google client, copy the suggested name and redirect URI from the guide and
choose the application type the step names. The guide lists the APIs and permission
scopes for the selected service. The last step shows which credentials are
still missing. After entering them, sign in and allow access. For mail,
calendars and contacts, check the read result in Inbox.

A service that takes a key instead of a sign-in asks for it in step 2, with the same note about all tools. The key
goes into one header of the connection, where header values live anyway. Lumen saves it **without** the checkbox,
asks the service for its tools (`POST /api/services/mcp/{id}/check`) and switches the checkbox on only if it answered;
a service with a public tool list can still reject the key when you use a tool. An address with `http://` is
possible only here, with the administration's permission for an unencrypted target and your own checkbox; a sign-in
needs `https://`. A certificate the server does not trust (self-signed, for example) is refused like everywhere, and a
`.local` name may not resolve from the server.

The apps have the same path as their own button: “Connect Google account” under Inbox → Accounts (mail, after
entering a Google address, and “Connect a calendar”) and in the Inbox settings (contacts). After that the
account is selected in the app. Existing connections can still be chosen there.

The list is in [`server/service_directory.json`](../server/service_directory.json). It holds only services whose
provider builds the MCP service and describes it, and where a self-hosted Lumen can get in: Lumen registers
itself there, the person creates a client there, or the person pastes a key from there. **None of them has been tried
with a real account**; what was checked on 25.12.2026 is the providers' documentation and their public sign-in
metadata. Atlassian (Jira and Confluence) needs its administration to add your Lumen's domain first, and Stripe ends a
sign-in after 14 days. Home Assistant, n8n, Nextcloud, Outline and Zapier take a key; your own GitLab signs in.

An entry states the name, purpose and address, permissions (`scopes`, left out where the service asks for none),
further targets that must be allowed, where applicable the app, a note shown before the sign-in or key (`before`),
whether only an `https` redirect URI is taken, and a guide with steps. It may ask for exactly this: the person's own
address (`address`: text and example; `{}` in `url` stands for it) and a key (`key`: text, header and prefix). A
connection set up from such an entry remembers it (`entry`) while its address stays, and the directory finds it again
by that. A guide may name how the client secret is sent (`token_auth`) where the service's metadata is silent. The
list and the guided setup have no code for any single service: whatever is special is in the entry.
`GET /api/services/directory` returns the entries with the targets still missing and the redirect URI.

## Services where you create your own client ID

Some services do not register Lumen as a program themselves. In that case, after “Sign in with the service”, Lumen shows the
**redirect URI** to copy and two fields: **client ID** and **client secret**. You create
an identifier at the service, enter the redirect URI there and both in Lumen. After that everything is as with any
other service: sign in, tools, approvals, automatic renewal, revocation.

The identifier and secret are stored encrypted with the access, like the sign-in itself. Lumen never shows the secret
again, stores it only once the sign-in has succeeded, and deletes both with “Revoke”. You enter another identifier
through “Enter another client ID”. The fields appear only if the service describes its sign-in and either names no
place to register or refuses there; only a service that describes nothing is tried at the usual address `/register`
(MCP 2025-03-26). With your own identifier, Lumen additionally asks the service for a permanent sign-in
(`access_type=offline`, `prompt=consent`); a service that does not know this ignores it.

### Google Drive, Docs and Calendar

This path has been checked against a **simulated** provider, **not against Google**. Of Google itself, on
24.12.2026 only what is visible without an account was observed (addresses, metadata, tool list); nobody
signed in in the process. The English labels come from
[Google's guide](https://developers.google.com/workspace/guides/configure-mcp-servers) of the same day.

**Before**

- Your Lumen Server is reachable with HTTPS under a public domain name. Google accepts neither an
  IP address nor a name like `lumen.local` as a redirect URI.
- You only need to reconnect your Google account after seven days if your app is set to **External** and **Testing**.
  This also applies to guided sign-in in Inbox or Calendar. Neither the domain nor the seven-day requirement applies to Gemini with an API key.
- The server administration allows these targets under Settings → Connections and devices → Service access → “Manage
  allowed destinations”:
  `https://accounts.google.com`, `https://oauth2.googleapis.com` and, per service, `https://drivemcp.googleapis.com`,
  `https://docsmcp.googleapis.com`, `https://calendarmcp.googleapis.com`.

For **mail, calendar and contacts in Lumen's apps**, “Connect Google account” is enough, and **Google Drive** for
tasks is an entry of its own (see “Known services”): Lumen guides you through the same steps at Google. The following
guide is for Docs and for using further Google tools in tasks.

**1. Create the connection in Lumen**

Settings → Connections and devices → Service access → Remote MCP connections → “Add connection” →
“Enter another address”:

- Name: `Google Docs`
- What to connect: “A service at an address”
- Secret endpoint: `https://docsmcp.googleapis.com/mcp/v1`
- Authentication method: “Sign in with the service (OAuth)”
- tick both boxes, “Save connection”

Then “Sign in with the service” and “Copy address”. Leave this page open.

**2. Create the identifier at Google** (once)

For a single person, Google's quick setup (“Quick setup for personal use”) is enough: project and identifier in
one go, without Google reviewing the app. The identifier applies only to your own account.

1. Open in a new tab
   [Google's quick setup for your own account](https://console.cloud.google.com/auth/overview/personal?apis=ws,wsmcp,tasksmcp&clientType=web&isAgent=true)
   and sign in with your Google account.
2. Under “Select Project”, create a project with “Create a new project”, for example `Lumen`.
3. Give the identifier a name. Under “Authorized redirect URIs”, click “+ Add URI” and paste the copied address.
4. Check that **“Use this client for an AI-powered agent”** is ticked. Without this setting Google refuses every
   request (“invalid token”).
5. Agree to the “Google API Services: User Data Policy” and “Continue”. Google switches on the necessary services
   and creates the identifier.
6. Copy **Client ID** and **Client Secret**. Google shows the secret only now; keep it until you have connected
   all services.

**3. Sign in**

Back in Lumen, paste identifier and secret, “Sign in with this client ID”, then “Open sign-in” and allow it at
Google. When it then says “Signed in with the service”, the connection is done.

You connect **Calendar** for tasks (`https://calendarmcp.googleapis.com/mcp/v1`) the same way (steps 1 and 3) with
the same identifier.

**Your events in Lumen's calendar** need their own connection to `https://calendarmcp.googleapis.com/mcp/v1self`,
which “Connect Google account” under Inbox → Accounts → “Connect a calendar” creates:
[Calendar contract](calendar-contract.md#google-calendar-through-a-connection-of-your-own).

**What Google permits here.** Lumen requests the permissions that the service itself names, and these are more than
Google's guide lists: for Drive also full access (`drive`, `drive.readonly`, `drive.file`), for Docs in addition
`documents` and `documents.readonly`, for Calendar all twelve `calendar…` permissions. If Google refuses one
of them, enter it in the Google Cloud Console under “Google Auth Platform” → “Data Access” → “Add or Remove Scopes”.
The **Google Drive** entry of the known services asks only for `drive.readonly` and `drive.file`.

**Which address and why.** Google offers two addresses per service. Take `/mcp/v1`: there Google itself asks back before sensitive
actions, and Lumen shows the question as a card (see “When a service asks back”). The choice on the
card comes from Google, including an “always allow”; according to
[Google](https://developers.google.com/workspace/guides/mcp-elicitation) there is no such option for the trash. `/mcp/v1self`
is Google's address for programs without questions and shows only what is possible without a question under Google's default rules.
**Lumen itself does not ask before every call for connected services:** in a conversation that you watch, Lumen can
thus create and change files and events, as far as Google does not ask back. Routines without a viewer only read.

**If it does not work**

- The sign-in expires after seven days: the Google project is set to “External” in the status “Testing”. Publish it under
  “Google Auth Platform” → “Audience” (Google then shows at sign-in that the app is unverified) or
  choose “Internal” in a company.
- `admin_policy_enforced`: the administration of your Google Workspace must allow the permissions.
- Several people of one company: instead of the quick setup, the administration creates a project with the audience
  “Internal” once (Google's “manual setup”: switch on services, enter permissions, “Web application”, the same
  setting for AI programs, redirect URI).

**From 01.02.2027**, Google requires that AI programs from outside fetch Workspace data through Google's MCP servers (or the
Google Workspace command line); from then on, direct calls to the REST interfaces get only the smallest
quota. Company-internal applications may be exempt. Details:
[Overview](https://developers.google.com/workspace/tools-safety) and
[Workspace AI Tools Addendum](https://workspace.google.com/terms/ai-tools/).

## When a service asks back

A service may ask you a question in the middle of a call (“elicitation”, protocols 2025-11-25 and 2026-07-28, only
forms). Lumen shows the question as a card in the task: the words and the choice of the service, plus the call that it
concerns. Nothing is preselected unless the service names a default. The task waits for up to seven days; after
your answer it makes the same call again, and only then does the answer go to the service. “Not now” means
no: the same call does not go out again in this run.

- You answer cards with fields in Lumen in the browser; a question without fields also on the iPhone and on the computer.
- No form asks for passwords, keys, tokens and payment data; Lumen refuses such a question. Lumen also does not answer
  the request to open a page.
- If the service has discarded its question in the meantime, it asks again on the new call, and the card says so.
- A Code task cannot wait for an answer; the service learns there that Lumen cannot ask back.
- If a service asks during a call from an app instead of from a task, the same card appears immediately over the app,
  and your answer completes the click. If the work waits in the background, a notification leads to the card;
  it also appears in the list immediately during the quiet time, only its push waits.
- A service following 2025-11-25 asks anew on the repeated call; Lumen answers only if text and fields are exactly those
  you have seen. Whatever the service does before its question, it does a second time.

## External event as the start of an AI routine

A routine of your own can have the trigger **External event** (`trigger:"external"`).
With it, a service outside Lumen, for example a Home Assistant automation, starts a
run. Together with a background approval, the routine can then read through the
connected service tools; switching things in the house (`lumen_house_call`) always waits for the person's permission, because
nothing in the house can be taken back. Here, too, there is no Home Assistant special path.

`POST /api/routines/{id}/event-key` with `{revision}` creates a key for the stored routine
and returns `{url,token,authorization:"Bearer"}` once. Only the
SHA-256 of the key is stored (`routine_event_inputs`, migration
`201_routine_event_inputs.sql`, purely additive). Creating it again replaces the previous
key; `DELETE` on the same path withdraws it. The routine list reports only
`event_key:true|false`.

The service sends `POST {url}` with `Authorization: Bearer <key>` and a
JSON object of at most 4.096 bytes: `{"id":"…","event":"…","data":…}`. All fields
are optional; other fields are refused. `event` and `id` have at most 160
characters. A repeated `id` does not start a second run (response `duplicate:true`).
The route knows neither cookie nor session. `event` and `data` are placed as JSON under the
stored instruction and are explicitly marked there as data, not as
instruction or permission. Sources, service approvals and background approvals remain
those of the routine.

Responses: `202 {"accepted":true,"duplicate":false}` for a new run. A wrong
or withdrawn key, an unknown, paused or a routine switched to another trigger
and an inactive account get the same response `401`; nothing
starts. `429` with a reason if the routine is still running or waits for permission, after six
automatic starts in five minutes (the same burst pause as for change triggers)
or when the AI budget is used up. Refused events are not stored and
not made up later. The run itself is an ordinary routine task in the
account queue (`rust/src/routine_events.rs`, `routine_jobs::external`).

For the owner, Lumen records every authenticated event with time, name, data and
effect (`routine_events`, migration `203_routine_events.sql`, additive): seven days,
at most 200 per routine, older ones are removed at the next event. The effect is one
of `started`, `duplicate`, `closed` (paused or other trigger), `busy`, `quiet`,
`burst`, `budget`, `invalid`, `too_large`; for unreadable messages no data is
stored. Attempts with a wrong key are not recorded, and the sender
learns nothing of all this. `GET /api/routines/{id}/events` gives the owner the
latest 100 with the state of the started run; the routine list names the last one as
`event_last:{at,event,outcome}` (`routine_event_inputs.last_*`, migration 202) and the
last run as `last_run:{state,created}`. `POST /api/routines/{id}/event-test` with
`{revision}` starts, for the signed-in owner, a real run with the event
`testereignis` over the same start path (same pauses and the same budget) and answers
with `{outcome}`.

In the web app there is an overview for routines with the views Schedules, Events
and Paused (`web/src/routines.tsx`), a single flow for creating and editing
(`routine-editor.tsx`: choose a template, then one page with start, instruction, services with the
existing background approval and the same consent, each by click;
after saving, address and key; templates are pre-filled instructions for
“Ask Lumen”, not their own server logic) and
per routine a page with events, runs and connection (`routine-detail.tsx`).
“Or describe it in one sentence” on the template page hands the sentence to a conversation with Lumen;
there the tool `lumen_routine_prepare` prepares the routine paused. For this it knows,
besides `schedule`, also `interval` (every `interval_minutes`), `external`, `document.changed`, `file.created`, `mail.received` and `chat.message` (`trigger`; for `mail.received`
with `senders` only for mail from these senders, for `chat.message` with `chat_id` for a chat of the person and optionally `senders`
and `words`, see `code-automation.md`). An event routine
prepared this way does not yet have a key; the owner creates it on the page
of the routine.

Limits: an event from outside carries no Lumen trigger chain. A feedback loop through
the service (Lumen switches, the service reports that as a new event) is therefore not
detected as a loop, but only limited by the burst pause and the AI budget; the service
should not report Lumen's own actions back. The service filters frequent events
before sending. During the quiet time of Lumen Notification, an event is accepted; only the run's notification waits until it ends.

Home Assistant example (`configuration.yaml`, key preferably via `secrets.yaml`):

```yaml
rest_command:
  lumen_ereignis:
    url: "https://LUMEN/api/routine-events/ROUTINE-ID"
    method: POST
    headers:
      authorization: !secret lumen_ereignis_bearer   # content: Bearer <key>
    content_type: "application/json"
    payload: '{"event":"haustuer_offen","data":{"zustand":"{{ states(''binary_sensor.haustuer'') }}"}}'
```

A connection that is entered as a system in the app **Infrastructure** is the exception to
“all published tools”: through it, in every task only tools that the service declares as
reading go out ([Infrastructure](infrastructure.md)). Tasks from this app also reach only
the connections entered there. For all other connections the above applies unchanged. What
a service answers, including with an error message, counts as foreign content: afterwards the
outflow guard rail applies to the web tools ([assistant-tools.md](assistant-tools.md), “Outflow guard”). It does not restrict changing calls
of a service after foreign content has been read; that belongs to the stages for
write tools.

`rust/src/tool_remote.rs` binds the checked configuration;
`rust/src/engine_process.rs` passes it to the normal OpenCode MCP client. Its
alias tools are deliberately allowed, built-in shell/file tools stay
blocked. `lumen-service-access` enables the model to discover, act and
check the result, instead of prescribing a flow.

The administrative origin list is a boundary for setup and trust.
It does not claim an IP-pinned HTTP proxy: Landlock limits TCP ports,
not target addresses. The approved MCP service itself must be trustworthy.
HTTP requires explicit consent; it does not encrypt content.
SDK 1.32.0 prevents the known forwarding of headers/sessions/content
to foreign redirect origins. OpenCode keeps its usual transport.

Remote MCP supports stored headers as well as a normal interactive OAuth sign-in.
Under service connections, choose “Sign in with the service (OAuth)”, save and
open the sign-in link. The pinned Python MCP SDK takes over discovery,
registration, PKCE, state/issuer check and token exchange. Tokens and client data
are stored encrypted in the existing personal service access; expiry and
renewal endpoint survive process restarts. Discovered
OAuth origins also need the administrative target admission.

The sign-in response belongs to the original, still valid browser session.
Sign-out, expiry, another session, a changed connection or revocation prevent
completion. The editing view and the model receive no tokens.
A renewed sign-in is visible; unclear tool write calls are not
sent again automatically. This integration was checked with a representative
OAuth service and does not claim support for every provider's procedure.
If a service already answers the connection setup without a sign-in, it counts as requiring sign-in if it says so
itself (metadata of the protected resource, RFC 9728).

API and worker start no local programs (your own ones run on the computer, see above). For explicitly
selected SSH stdio programs in a Code project, [the execution guide](../deploy/code-execution.md) applies.
At most 16 active connections and 50
service accesses; unchanged editing keeps secret values by leaving them out.
Existing HTTP services and Vault approvals remain their own routes.
It is no general promise that all desktop system tools or
every routine are now available on the server.

The engine build is stored under `deploy/engine/build-engine.py` with the complete
source patch and pinned inputs; `deploy/Dockerfile` builds it in
its own stage. The qualified target platform is Linux x64. For a
release, the measured binary hash and the security/compatibility
probes of the concrete artifact are additionally checked.
