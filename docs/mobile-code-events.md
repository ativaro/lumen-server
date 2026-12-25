# Mobile Code: events and checked execution

Additive contract on server `235abcc`. The existing v3 engine executes;
Mobile stores and checks the same plan. No local second event engine.
This contract describes the candidate, not an installation that has already happened.

## Catalog

`GET /api/code-library/event-catalog` returns `{version:1,categories:[...]}`.
Each category has `id`, `title`, `trigger_kinds`, `available`, `requires_setup`,
`sources` and `setup` (existing app area). `sources` contain only the person's own
readable sources: `id`, `title`, possibly `revision`; no credentials. Eight IDs:
`file`, `message`, `calendar`, `project`, `note`, `service`, `clock`, `manual`.
Missing connections are shown as a setup step; no invented source and no
activation of a mere example message.
Service sources add `available`, `requires_setup` and the explicit
`setup` API path. An existing service connection stays selectable even when
the authenticated input and a real example message are still missing.
File and folder names respect the current Drive/Photos device share.

## Saved plan

Compatibility limit for older editors: `PUT /api/code-library/{id}`
optionally accepts `event_settings_version:1`. If an existing v3 start contains a
new event kind or `trigger.event`/`trigger.recursive`, a change of its parsed
start config object needs this explicit support. Without it, 409 follows before
any change/pause. Mere JSON formatting and changes to title/actions with an
unchanged source remain possible. Rights and entry CAS are still checked. Create
does not need the marker. The old web editor gets no new event controls through
this, but cannot unnoticed delete extended settings when the source is switched.

Unchanged `Entry.kind="automation"`, `Entry.definition.flow` as a JSON string:
`{version:3,nodes:[{id:"32 lowercase hex",kind:"manual",title:"Wenn",config:"JSON"},...]}`.
`manual` is the existing technical start block type for all triggers.

| Category | Start config (`manual.config`, store as a JSON string) |
| --- | --- |
| Manual | `{kind:"text",text:"gewählte Eingabe"}`; existing content blocks `blocks` stay usable |
| Schedule | existing source plus `trigger:{kind:"clock",clock:{kind:"daily",time:"09:00",date:"2026-10-24",days:[0],month_day:1,minutes:60},timezone:"Europe/Zurich"}`; once/daily/weekly/monthly/interval |
| File | `{kind:"file",ref:{kind:"file",id:UUID,revision:1,mode:"reference"},trigger:{kind:"file"}}` or `trigger:{kind:"folder",folder_id:UUID,revision:1}` with an explicit test file; only for the folder optionally `event:"any"|"created"|"changed"` and `recursive:true|false` (default false). Subfolders keep their own rights. New file families use the newest content on fast replacements, but still count as added |
| Project | `{kind:"project",project_id:UUID,revision:1,trigger:{kind:"project",event:"any"}}`; event `any`, `task_status`, `task_created`, `material` |
| Notes | `{kind:"file",ref:{kind:"note",id:UUID,revision:1,mode:"reference"},trigger:{kind:"note",event:"changed"}}`; event `changed` or `created`; for `created`, `trigger.project_id` is mandatory. The chosen note only serves as a test example, new readable project notes replace it. Linking a project afterwards is also detected; project membership alone grants no note rights |
| Message | `{kind:"message",text:"",trigger:{kind:"message",account_id:UUID,mailbox:"INBOX",sender:"",sample:{uid:123,validity:"456"}}}`; actual IMAP access; sample from the selected mailbox |
| Appointment | `{kind:"calendar",text:"",trigger:{kind:"calendar",account_id:UUID,calendar:"/ausgewählter/kalender/",event:"upcoming",minutes:30,sample:{uid:"event UID",start:"ISO8601"}}}`; event `created`, `changed`, `upcoming` |
| Service | `{kind:"text",text:"",trigger:{kind:"service",service_id:UUID,revision:1,event:"",sample_id:UUID}}`; only real authenticated accepted messages of this configured connection |

The structure check allows unbound drafts. Test/activation require a concrete
available source. Message/calendar use existing connectors with their
rights/revocation checks; content is not invented from free client text.

`condition.config` stays a JSON string, e.g.
`{all:[{field:"extension",op:"equals",value:"pdf"},{any:[{field:"filename",op:"contains",value:"Rechnung"},{field:"filename",op:"contains",value:"Invoice"}]}]}`.
`all`, `any`, `not` stay recursive, typed and bound to available fields.

## Checking an event

`POST /api/code-library/{id}/event-test`:

* `{revision:N,mode:"explain",event?:{duplicate:false,own_change:false,...}}`
  checks source/trigger filters/conditions and explains non-matches, duplicates
  and own changes. Response `{mode:"explain",qualified:false,writes:false,
  matched:Bool,trace:[{stage,title,matched,reason}],entry_revision:N}`.
  Own examples are explanation only and never qualify.
* `{revision:N,mode:"run",idempotency_key:UUID}` starts the existing real
  `testing:true` run with a really selected source. Response
  `{mode:"run",qualified:false,writes:false,entry_revision:N,run:MobileCodeRun}`.
  Then `GET /api/code-library/{id}/block-runs?selected=RUN`. Only an actually
  successfully completed test of the complete saved plan allows activation.
  Reading/AI real, result actions suppressed. The test consumes no
  events/change states and activates nothing.

Existing paths stay: `block-preview`, `block-runs`, `block-trigger`.
Activation `PATCH .../block-trigger` with
`{revision:entryRevision,trigger_revision:statusRevision,enabled:true}`; no
simulated test token and no bypass. Changes withdraw the old permission.

## Later confirmation

A real run durably pauses at the `approval` block and creates a deduplicated
decision card `origin:{kind:"code_run",id:runID}`. Opening it leads to the same
run. `POST .../block-runs/{runID}` with
`{revision:runRevision,action:"approve"}` confirms exactly this current run;
`cancel` rejects. Rights and versions are checked again before further actions.
The existing worker execution then continues, even with the app closed.
Test runs create no decision card/delivery.

Explaining actually reads the chosen source, but uses no AI and executes no result action. Conditions after AI or other data-changing steps stay `pending`, `matched:null`, `requires_full_test:true`. The same applies to an event-specific filter when the example contains no `event` metadata. They are not output as a certain non-match. With an explicit `event`, matches and non-matches can be explained; this still qualifies no activation.

Service input: `POST /api/code-library/service-inputs/{serviceID}` with `{revision:serviceRevision}` returns `path` and Bearer `token` once. Configure only this chosen service; never send the token to AI. Setting up again revokes the old token and creates a new input version. At the returned path `POST {id:externalID,event:"name",text:"Inhalt"}` with Authorization Bearer; the same ID and content within the input version repeats safely, different content 409. After 5,000 messages per input version, backpressure applies. Explicit key rotation keeps all older messages and opens new capacity; affected automations need a new trial and permission. In total at most 20,000 messages per service stay stored; when retention is full, explicit cleanup is required. Stored samples and open runs are kept as historical data, but are never rebound into the new version. Additional explicit cleanup: pause affected automations, then `DELETE /api/code-library/service-inputs/{serviceID}/events {revision,confirm_discard_history:true}`. The confirmation expressly warns that even older messages that have not been processed yet are removed for good. Current event identifiers are kept until rotation for safe deduplication. Deleted historical sources cannot be read again in old runs.

Remote inputs store a source signature (calendar including ETag and content). Before AI, result actions, permission, activation and display, the actual source is checked again; changes or deletion stop the run. The current reader also needs the matching Inbox/service rights in addition to the original execution permission.

Calendars are read in the existing limited 90-day window (at most 500
appointments). Created/changed follows the stable appointment UID, so that a
shift in time counts as a change. Series use their resource ETag for this;
without this version, series monitoring explicitly cannot be activated.
Upcoming stays deduplicated per UID/occurrence and due time.

Operation: `LUMEN_CODE_EVENTS=false` pauses producer and connector polls and blocks new starts, activation, continuation and ingress (503), while pause and cancel stay reachable. The worker reports `code-events-producer-paused`. There are at most two concurrent connector/remote checks; existing transport time and size limits apply. The calendar lead uses due times with a stored check cursor, including zero minutes and at most 24 hours of catch-up.

Practical limits of the existing runner stay: at most 24 automatic runs per user
within 24 hours and one open run per automation. Local events are checked every
15 seconds; permissions and delayed steps survive closing the app. This is no
unlimited or immediate event processing. IMAP reads at most 300 new headers per
observation; larger backlogs demand a renewed check instead of silently lost
messages.
