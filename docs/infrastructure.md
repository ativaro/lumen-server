# Lumen Infrastructure

Status: build step 4 of 23.11.2026, with the “Add system” dialog in one pass, and the
**read-only access** of 25.11.2026 (block 1b, section “Read-only access”) and the **plan without a task** of
26.11.2026 (block 1c, section “Changing with permission”: a change needs exactly one permission, which belongs to the plan
that was shown). Lumen reads;
**it can change something only if the owner explicitly allows it for each execution**, on systems that he
has unlocked for this. Build step 1 brought systems over remote MCP connections, step 2 systems over SSH, with one
Notes collection per system and tasks that the owner approves. Step 3 opens SSH for all
accounts to targets that the server administration has approved, and brings the web interface
(HTTP API) as a third way of access. Step 4 brought changing commands and calls: Lumen
proposes, the owner allows it in the browser or on the phone.

The app serves to keep an eye on other IT systems: virtualisation, storage,
firewall, switches, servers, cloud. It is not meant for Lumen’s own environment; “Lumen
System” stays unchanged. The code knows no vendor and no thresholds. How
the stability, performance and security of a system stand is graded by the model by the standard of the
owner; only rules and tools are built.

## Using the app

The app stands in the server’s app navigation directly after “Code & Automation”
(`?app=infrastructure`); from a window width of 1920 pixels it is visible in the bar, below that
under “All apps” or while it is the open app. The header, the five views and
the two columns have fixed dimensions: switching the view swaps the content of the left column,
long content scrolls in its column. The page shows first the little that counts; details
unfold on request.

- **Today:** “Needs you” (proposals waiting for your permission; findings of the levels “Important” and
  “Notice” with system and state, a click opens the page of the system or part at that state; one line per
  task that waits for your approval and whose approval has an effect, it leads to
  “Tasks”; not named are reading tasks of a system with read-only access and no task
  of a system whose only access is a read-only access), “Coming up” (deadlines that have
  passed or end within 60 days; “All deadlines” unfolds the
  whole list by date) and “Areas”: one row with the nine areas, each with its sign
  and number. The tab carries the number of things that need you.
- **Inventory:** on the left the areas (Everything, Compute, Storage, Network, Security, Services,
  Backup, Workplaces, Environment, Cloud) with the number of their parts, next to them the list with
  name (kind and location below it), operation, stability, performance and security, 50 at a time, with
  search and “Only what is not in order” (a state “Notice” or “Important”). A part stands
  in the area it exists for (see “Inventory” below); the entered systems stand
  in the list themselves. A click opens the page of the system or part (see “Three
  states, system page and settings”). Below the list unfold the findings and the recorded
  facts of the area, with system, state, time and sources.
  “Add system” is a dialog of fixed size: enter an address, Lumen checks what
  answers there (next section), access, getting to know. It enters a system over SSH or
  over its web interface; an existing personal
  [remote MCP connection](remote-mcp.md) is the second way in. Name (suggested from the
  address), kind and location can be adjusted. A password is entered nowhere; for a
  web interface you paste the token of a read-only account (or enter the application ID and secret of a
  [sign-in](service-access.md#sign-in-with-an-application-id-and-secret)) or choose an existing
  [service connection](service-access.md) to this target. “Add as read-only access” makes the access a
  read-only access: then there is no first task to approve, and Lumen checks the system right
  after connecting for the first time (see “Read-only access”). At most 50 systems, each name once. Removing
  (in the settings of the system, with the name typed in) deletes the entry with findings,
  plans, approvals and the SSH key; the connection and the notes stay.
- **Tasks:** A task is a list of commands that the owner has
  approved for a system; a note with one section per system is one task. The line says whether it only reads or changes and on how many
  systems it exists. Unfolded, the systems stand with the state of their task; selectable are
  those with an approved task and an open access. “Run” on n systems starts a
  Lumen task (button text `aufgabe-ausfuehren`), as often as you like: Lumen runs reading lines, it proposes
  changing ones and waits for permission. How this works is stated once in the instructions `lumen-infrastructure` (“Running an
  approved task”); the button, the standing approval and the routine name only task and systems. Tasks that are not yet approved anywhere stand below under
  “Waiting for your approval”. “New task” lets Lumen draft a task for the selected systems:
  either from a **template** (19 ready-made tasks, ordered by the usual
  rhythm: Morning round, Did the backups run?, Storage healthy?, Cluster healthy?, Pending
  updates, Certificates, Notable log entries, Firmware level, Growth, Patch, Clean up, Snapshot
  before a change, Renew a certificate, Test a restore, Review access, Open ports,
  Save the configuration, Control, Deploy) or freely described. Both are button texts
  (`entwerfen-<Kennung>` and `aufgabe-entwerfen`); name, goal, “reads” or “changes” and rhythm are shown
  by the page, the goal and a stop in words stand in the button text, the shared rules in the instructions
  (“Drafting a task”). Lumen finds the lines per system while drafting in the vendor’s documentation, and they hold only after
  the approval. You set the rhythm yourself afterwards. **Regularly:** next to “Run”, “Create as a routine …” (“Daily at
  7 a.m.”, “Mondays at 7 a.m.” or “On the 1st of the month at 7 a.m.”, time zone of the browser) creates an ordinary routine for
  the currently selected systems; the page then shows “Under Routines”. Time, pause, text and deleting are there,
  and its runs stand there. Its text names the note of the task by its ID, never by its title: what a routine
  says counts as words of the person. Reading things run, changing ones wait as a proposal for your permission; a
  standing approval does not apply to its run. A single change needs no task (see “Changing with
  permission”); tasks exist for named and recurring procedures and for the actions on a part („Steuern“ (“Control”),
  „Bereitstellen“ (“Deploy”)).
- **History:** proposals and what became of them, the log of the calls that concern the systems (the
  tools of the app and calls on the connection or the service connection of an entered system), from every
  conversation of the person, for co-caretakers only from conversations with a Lumen task of the app, including refused ones,
  and, to unfold, the documentation pages that were read. What belongs to a removed system is no longer there.
- **Rules:** what Lumen may do, the state of the emergency stop, the fixed rules to unfold and per
  system the number of reading and changing commands, calls or tools.
- **Header:** “Emergency stop” halts everything that changes (see below). If a proposal is waiting, it stands
  under “Today” and on the page of the system, at the finding it fixes; a click shows the preview. “Discuss with Lumen”
  opens the Lumen column at the question; in narrow windows that is its way in.
- **Lumen column:** “Check now” in the header sends the task text “Check state” (`system-pruefen`) with all systems, below it questions to Lumen (ordinary questions, “State check and questions”). Both
  are ordinary Lumen tasks with work steps; they also stand under the conversations. What concerns several systems
  (a check of all systems or of a group, patching, a task on several systems) is one Lumen task
  whose text names the systems; Lumen works through them one after another in this one run. The Lumen column shows the run; the
  header says when a system was last judged completely. While a task is running in the column, it says
  “Lumen is working” instead (if it waits for a permission: “Waiting for permission”), and “Check now” is locked in the header and
  on the system page, so that no second run starts alongside. A running button task of the app that you started yourself stands
  in the column again after reloading; a typed question does not, nor a follow-up question in its conversation: it stands
  under “Conversations”.

There is no dry run, no maintenance window, no independent execution without permission (trust per
task), no cross-check, no “I will do it myself”, no execution of whole plans in one
go, no SSH key from the Vault and no forecast. The interface shows nothing for these.
What has run since a point in time is delivered by `lumen_news_since` (section “In `lumen_news_since`”).

## Three states, system page and settings

Since 25.11.2026 after the approved draft “System page with three states”
(local draft, not in the repository).

**Three states.** Every system and every part has **stability** (does it run and does it keep its
data: outages, errors, crashes, backups), **performance** (is there headroom: load, memory,
space, waiting times) and **security** (updates, logins, what is open to the outside, certificates),
each **Healthy**, **Notice**, **Important** or **Unknown** – sign and word, never colour alone
(●, ▲, ◆, ○). There is no longer a single “State”. During a check Lumen grades by the
**standard** of the system and records per state one sentence and the readings it
rests on; every finding belongs to exactly one of the three, also findings “Healthy” (“All 9 services
are running”), so that it is visible what was looked at. Lumen does the assignment and the grading, no
fixed code. **Unknown is a real value:** what was not read is unknown. A
part that Lumen knows only through the system carrying it has no security of its own: it stays
unknown until it is entered as a system itself; then the app shows the security of that system
(same name). A stopped part is not measured: its performance is unknown.
The server fixes both, whatever was recorded.

**Standard.** Per system one sentence per state in the words of the owner, with defaults
(`infrastructure_settings::STANDARD`), changeable under Settings → Check; leaving it empty restores the
default. It stands in the rule text at the system and applies from the next check; on the
system page it stands below the selected state.

**System page.** Path “Inventory › System”, header with kind, location and recognised product, “Checked …”,
“Check now” (the task text
`system-pruefen` with this one system) and “Settings”. Below it the three states as tabs (the
most urgent one is selected, arrow keys switch), on the left the readings, on the right the findings with
“Fix …” or “View plan …” directly at the finding, at the bottom the standard. If the system is set
to “read only”, is locked or the emergency stop is on, the buttons are off and a sentence leads to the
settings. Then “Beneath”: the parts as the same table as in the inventory (operation, three
states, actions from rounds 1 and 2, selection of several), “Read in again”; next to it “Storage” (what
the system provides as a service), “Tasks” (with approval status, “New task”) and “Recent
changes”. Access, host key and “Remove system” are no longer on the page. A
system from before the single collection shows a short notice with “Set up again”.

**Page of a part.** Path “Inventory › System › Part”, the matching actions in the header,
the same three states (standard of the carrying system), “Lumen cannot do this here yet”, deadline and
relations. A part has no settings of its own.

**Settings** (own view, five areas):
- **Access:** the **read-only access** (“Add read-only access” with a second account or service connection,
  or “The access above can only read”; “Remove”); over SSH change user, address and port (“Save and review”), “Renew
  key” (new key, “Copy command”, “Added, check now”), host key
  “Pin again” (only with “Matches, accept” after comparing on the system), “Check
  access” and locking/unlocking. Over the web interface the service connection (changed under
  Settings → Service access), the certificate “Pin again”, “Check access” and locking;
  over MCP the connection.
- **What Lumen may do:** “Read only” or “Change with permission”, below it “Without asking”: the lines that
  the person allowed in advance and that run without a new permission, each with “Take back” (and “Allow again” if it is paused).
  Empty: “Nothing. Every change needs your permission.”
- **Check:** how often Lumen looks – a routine for the task “Check state” of this system (possible only
  once it is approved there) –,
  the notification (“Important promptly, notices in the daily summary” as the default, “Everything in
  the daily summary”, “Only in Lumen”) and the standard.
- **General:** name (not changeable: it stands in the note and in the sections of the tasks),
  location, kind, product with “Get to know again”, the note of the system in Notes.
- **Remove:** with the name typed in.

**Trust boundaries.** Changing access, renewing a key and pinning the host key or certificate
again is possible only for the person in the browser (`guides::person`), never for a device or the
model. Over SSH the server creates a waiting access in the code runtime for this (with the
previous key or a new one) and logs in with it (only the empty command `true`).
Only after the login has passed does the system use the new access, and only then is the old one
deleted; if it fails, everything stays as it was. A new key goes only to a system that
shows the recorded host key; the server takes over a different host key only with
the fingerprint that the person compared and sent back. A group key is kept
on a change of address or host key; “Renew key” gives the system one of its own.

**Findings from before the three states** have no state. They stand on the system page under
“From a check before the three states” and under “Today” as before, until the next check
of the system replaces them; nothing is rewritten.

**Without asking.** At the explicit wish of the owner this loosens one guard rail: a
single, exactly known changing step on a system may from then on run without a new permission.
- *What is allowed:* the system and exactly one line with the note and the content hash of its
  approved task (the same check as when allowing), for an action also the part. No
  placeholder, no class of actions (`infrastructure_allowances`).
- *Who and when:* only the person in the browser (`guides::person`), only from a step that ran on this
  system with permission and ended with a passed check afterwards: in the dialog of the step under
  “Recent changes” with “From now on without asking …”, which shows the line, what it applies to and the limit,
  then “Allow” (`POST /api/infrastructure/allowances` with line and hash, as seen).
  What is allowed is always exactly the one changing line that the dialog shows, with at least one reading line
  after it (`infrastructure_changes::unasked_step`). A plan that ran with permission and created
  restore points before this line can be the starting point; the restore points are not part of the
  permission.
- *Never without asking:* deleting, deploying, reverting to a restore point – as an action and
  as a line that a task of the system, approved or changed since, marks that way –, series, plans with more than one change or without a
  check afterwards, plans with a line from no approved task (such a line is first
  kept as a task and approved). The server refuses this, not only the interface.
- *When it takes effect:* in every run of the person, whether app, conversation, routine or task of a program.
  The model proposes with `lumen_infrastructure_propose` as usual; the server accepts the proposal at once only if all of this
  holds: its only changing line – a restore point also counts as one – is exactly one
  allowed line (note, hash, line) with at least one reading line after it, it names an
  open finding “Notice” or “Important” of this system (for a part: of this part or
  of the system), the system is set to “change with permission” and is not locked, the emergency stop is off,
  the permission is not paused, its last run was at least one hour ago and no
  change is running on the system. Otherwise the normal proposal is made. Whether the situation calls for the change
  is decided by the model (the rule and the check task name `without_asking`). By the same rule the finding it names
  rests on what that run read at the system: what someone writes (a mail, a request, an event a system sends) is never
  enough. That is a rule for the model, in every run alike; the server does not check what the finding rests on.
- *Execution:* The proposal is taken as `unasked`; the tick of the clock (`routine_jobs` →
  `infrastructure_changes::unasked`, every two seconds in the API) checks it again as when allowing, plus
  whether the permission still exists and is not paused, and sends it the same way (`execute`). If it
  has meanwhile been taken back or is paused, the proposal ends as “expired” with “Not run: the
  permission was taken back.” or “Not run: the permission is paused.”; nothing is sent. In the change log stands “Without asking: allowed
  by … on …”, in “Recent changes” “without asking”. Afterwards always a notification in fixed
  words of the server: “run without asking” with the result, otherwise “… failed” or
  “… not run” with the problem; the line stands only in the app.
- *Paused:* as long as the system is set to “read only”, and after a run that did not end well
  (including a failed check afterwards), until the person allows it again (`…/renew`, only as long as the
  task has the allowed content). Taking back takes effect at once (`DELETE …/allowances/{id}`); with the
  system its permissions go. Fixed limit: at most once per hour per permission.

**Notification per system.** Until this stage a check run produced no notification about findings
(only a failure of the task). Now the end of every run that has reported a system as completely
judged (`infrastructure_settings::checked`) writes, for each system judged that way, a notification
with the key `infrastructure-findings:<System>`: fixed words with the name of the system and the
number of open findings “Important” and “Notice”. It reaches the owner again only if one of the
numbers has risen (a new or sharpened finding), in the way the system says: “Important
promptly, notices in the daily summary” (promptly if the number “Important” rose, otherwise
in the summary), “Everything in the daily summary” or “Only in Lumen”; the quiet time
and the hour of the summary of the account apply (`notification_delivery::publish_as`). Fewer
findings change the text silently; if none are open any more, it is done.

## Checking what answers at an address

`POST /api/infrastructure/probe` with `{address}` (`rust/src/infrastructure_probe.rs`) is the first
step of the dialog. The server opens connections for this, so the same limit applies as for
every target:

- only a person in the browser, at most ten requests per minute and account;
- the input is a name or an address, optionally with `https://`, `ssh://`, `benutzer@`,
  port and path (the path is discarded). From it at most four fixed targets arise: SSH on
  22, HTTPS on 443 and both on a port that is named;
- an account without administrator rights reaches only targets that stand in the allowed service destinations
  (`ssh://adresse:port`, `https://adresse[:port]`); another target is named as “not approved”,
  without name resolution and without a connection. An administrator reaches every target;
- for all, the address rules of the service destinations apply (no loopback, link-local, multicast,
  unspecified); the connection goes to exactly the checked address;
- over SSH only the greeting of the server is read and nothing is sent; over HTTPS a
  `GET /` goes out without a credential, without redirect and without proxy, TLS against the host name, four
  seconds, at most 64 KiB. No login.

The answer names per target `open`, `closed`, `unverified` (HTTPS with a certificate that no
authority confirms; the fingerprint comes along as `certificate`, read in a handshake without a
request), `untrusted` (something answers there, but not over HTTPS) or `unapproved`, whether the target stands in the list, and as short plain text
(80 characters) the software from the SSH greeting or the `Server` header and the page title.
In addition a name suggestion (first part of the host name) and the user from the input. The code
knows no vendor: the user chooses the kind in the dialog as a first assumption. While getting to know the system
the model records what it recognises (`lumen_infrastructure_record` with `system_kind`); that replaces
the assumption, and the dialog then shows the kind.

If a target is not yet approved and the person is an administrator, they approve it right in the “Access” step
(`POST /api/services/origins`, the same way as in the settings). Over SSH the checkbox is
optional, over the web interface necessary. Someone who does not administer sees the missing entries to
copy and can ask the server administration for them with “Request approval”
(`POST /api/infrastructure/requests` with `{origins}`, at most four, written as named by the
check; five requests per minute and account). For this the server creates for every administrator a notification
with fixed wording (“Needs you”) that names the name of the account and the targets; it leads to
the settings. Nothing is approved or opened by this. The notification does not resolve
by itself when the target is approved.

## Changing with permission

**Level per system.** A system over SSH or web interface is set to “read only” (default)
or “change with permission” (`infrastructure_systems.level`: `read` / `confirm`). Only the owner switches
this, only in the browser (`POST /api/infrastructure/systems/{id}/level`); raising it asks back.
Going back to “read only” closes the open proposals of the system. MCP systems stay reading.

**Proposing.** In every entitled run Lumen proposes a **plan** with `lumen_infrastructure_propose`
(`steps`): up to twelve lines in the order in which they are to run,
reading ones for the checks before and afterwards, the way back where there is one, at least one changing one – or
reading ones only (see “Only looking” below). A
single changing line (`command`) is a plan with one step; it must stand in an approved
task. For a change Lumen drafts no task and does not ask for its approval:
the one permission applies to the plan that is shown. Each line is checked as when reading (system, lock, values,
target approval, service connection), and in addition: level “change with permission”, no system whose only access is a
read-only access, emergency stop off, at most five open proposals per system. Nothing is run
in the process. `lumen_infrastructure_run` still refuses changing lines and points to proposing.

**Only looking.** A plan may consist of reading lines only, for what the read-only access does not reach (for example
a log only root may read). It changes nothing, so it needs no risk, no way back, no check afterwards and no earlier
reading; level, lock, emergency stop and the one permission bound to the plan are the same. The card says that the
plan only reads (that of a line of its own is Lumen's statement, not a checked fact), before the permission for a run
over several systems only when every plan of it does. Lines run under the reading
limits (30 seconds, 12 KiB); longer output is cut and the step carries `truncated`. Whatever becomes of such a
line, nothing is “unclear” about a change; also an execution that never reported back counts as failed. The step keeps
everything that came, `lumen_infrastructure_read` with the proposal's id returns it whole, the lists and the page 600
characters (`more`, and the card says so), the change log 2000. Such a plan is no change: it does not count for “changed by Lumen” in the target state comparison or
in the news, and not under “Recent changes” of a system. What the read-only access may read still runs without asking.

**Text for a command.** A changing SSH step of `steps` may carry `input`, the text the command reads on its
input: a configuration file (`tee /etc/app.conf`), a page, the commands of a device. It goes out byte for byte (no
placeholder is filled, nothing is added), over the same SSH connection, directly or through an outpost. The card shows
it word for word (folded above twelve lines or 600 characters, never cut), it is part of the plan's hash, and the step
and `lumen_infrastructure_read` keep it exactly; the change log shows it too, with ``` written as ''' and without
trailing blank lines. At most 4 KiB per step, the same bound as the body of a
call; more goes in several steps that append. Line breaks and tabs are allowed, no other control character and no
invisible character. It is stored in plain text: no way for passwords or keys. A reading line and a call of a web
interface take none. A step with `input` is always a line of the plan's own, also where a task lists its command
(`infrastructure_guides::fed`): the plan needs risk, way back and check afterwards, it never runs without asking or
under a standing approval, and it cannot become a task.

**How long a proposal waits.** Seven days, as long as every run that waits for the person
(`service_calls::RUN_WAITS_DAYS`; default of the column since migration
`300_infrastructure_plans_wait.sql`, older rows keep their time). The app shows at every
waiting proposal when Lumen made it (“today”, “yesterday”, “3 days ago”), and until when it
holds. If a new plan replaces open ones, Lumen names their IDs in `replaces`: they close in the
same step as “expired” with “Replaced by a newer proposal.”, and their notification is
done. Only what is open and concerns one of the systems of the new plan can be replaced; otherwise
nothing is proposed and nothing closed.

After proposing, the task waits in the same conversation. As soon as the result is settled for all proposed
plans, Lumen carries on by itself. That also holds after a refusal,
an error or the expiry of the deadline. An unclear execution stays recognisable as such.

**Where a line comes from** (`infrastructure_guides::plan_step`). If it stands word for word in an
approved, unchanged task of the system, what counts is how the task marks it (“reads”
or “changes”), and the step keeps the note and hash of this task as before. Every other line –
also one that stands only in a task changed after the approval – is a **line of the plan
from no task** (`free`): Lumen wrote it itself, states whether it reads or changes
(`kind`), and names the page (`source`) if it read one for it; otherwise the line stands
there with “no source”. There is no duty to name a vendor page (decision of the user of
09.12.2026; before, every such line had to name a page that was read). For a plan with such
lines the server additionally requires:
- the form of a line of a task (`infrastructure_guides::shaped`, the same check as when
  reading a task): one line without a backtick, at most 500 characters, no control characters and
  no character that one does not see or that reorders the display (soft hyphen,
  zero-width characters, direction marks and embeddings, line and paragraph separators, invisible
  operators, byte order mark, tag characters, every space other than the normal one; since
  block 1c this also applies to every line of a task when a draft is read, tasks already approved
  keep running from their stored lines), over
  SSH not beginning with “-” and, when reading, a single simple command without chaining, redirection
  or substitution (changing SSH lines may be chained, as in a task); over the
  web interface `METHOD /pfad` below the origin, reading `GET`/`HEAD`, changing
  `POST`/`PUT`/`PATCH`/`DELETE`; placeholder values as in a task, but `<name>` is a placeholder only when `values`
  gives it: any other `<…>` of a changing SSH line or of a body is text and is sent as written (a reading line stays
  one plain command, a path takes no `<…>`, and a line that a task of the system lists keeps the task's rule);
- a changing call may carry a **body** that Lumen writes
  (approval of the user of 29.11.2026): after the path and exactly one space on the same line,
  checked like the body of a task (a JSON object or a JSON list, placeholders only in
  JSON strings), at most 4 KiB, without a backtick, control character or invisible character – also
  not as an escape such as `\u200b` (`\n` and `\t` remain allowed as visible escapes). The body is
  part of the line: the preview shows it word for word, it goes into the hash of the plan, and a different
  body is a different plan with a new permission. The 500 characters apply to the `METHODE /pfad` before it.
  Otherwise “Infrastructure guard: The body of a changing call …”;
- `risk` (low, medium, high) and `rollback` (the way back in words). `sources` are not mandatory;
  what Lumen names are only pages that this conversation has read with `lumen_web_read` (otherwise
  “A source was not read … in this conversation”), and the `source` of a line counts only if
  it is one of these pages; every other line stands there with “no source”;
- at least one reading line after the last changing one (the check afterwards);
- that this conversation has already read the system, with `lumen_infrastructure_run` or with a plan
  that only reads and ran to its end: the plan rests on the state that was read.
Otherwise nothing is proposed, with the reason. The proposal (`infrastructure_proposals`) keeps per
step the kind, line, values and the exact line that would be sent, for lines from no task
`free` and `source` (note `nil`, hash empty), plus `risk`, `rollback` and `sources` (migration 223).

**Plan with one permission.** The preview shows each line verbatim in the order of execution,
per step “reads only” (marked so by an approved task), “read-only by
Lumen's word” (a line from no task that Lumen states to be reading – nobody checks that) or
“changes” (changing ones highlighted), where it comes from (“from the approved task …” or “from
no approved task · Source: title (host of the address)” – the title is Lumen’s text, the
host says where the page lies –, for a line without a page that was read “… · no source”, also for a
restore point and a way back), risk, way back, sources and Lumen’s reasoning as its statement.
The dialog says how many lines the permission covers (“Lumen runs exactly these N lines”): the person
allows every line shown, reading or changing. For a run over several systems the dialog shows
every plan of the run with all lines before “Allow all n one after the other” is possible, and the permission names
the hash of every plan shown (`{plans:{id:plan}}`); a missing or different plan is refused.
The hash proves that the page loaded exactly this plan, not that the person read it. “Allow plan” applies once to exactly this
plan: the page sends the hash of the plan shown (`plan`, formed from the system and the kind and line
of every step in their order, `infrastructure_changes::plan_hash`); a different hash is
refused (“The plan is no longer the one you saw”), and nothing runs. A line changed
after the permission does not exist; a new plan is a new proposal and needs a new permission.
Each line is checked at proposal and at allowing as it was proposed. The server sends
exactly these steps one after another over the access of the system, never over a read-only access (reading ones
with 30 seconds, changing ones with 10 minutes), and before every further step asks the guard rail again:
emergency stop, lock, level, form of the line and, for lines from tasks, their content (the target approval applies
to the run). The first step that does not end well (exit other than 0, HTTP
without success, refusal, unclear outcome) ends the run; the following ones are not sent
and are shown as “not sent”. Each step shows its outcome as soon as it is settled. Whether a
check afterwards has passed is decided solely by its exit code or HTTP status; the server
interprets no output. The change log names the one permission and every step, a line from
no task as “From no task” (a reading one of these as “read-only by Lumen's word”) and such
a plan as “Plan by Lumen”.

**What cannot be read and what is open** (09.12.2026): according to the instructions (skill `lumen-infrastructure`) Lumen does not
ask back about this. What its reading does not show stands as a reading line at the start of the plan, which runs
over the access of the system; assumptions and what no line can accomplish stand in the reasoning.
This is instruction, not a check by the server.

**A plan becomes a task.** After a plan that ran with permission and was checked afterwards, the
preview offers “Keep as a task …”: enter a name, “Have it drafted” starts `aufgabe-entwerfen` with
`proposal`; Lumen creates the lines of exactly this plan as the draft of a task, the person approves
it like any other. Only then can a line from it run “without asking”.

**Residual risk of a plan from no task.** With the permission the person allows exactly the lines shown
in this order on this system, over its changing access. For a
freely worded line the server checks its **form** (above), its placeholder values, the target, the level, lock and
emergency stop, that risk and way back are named, that every named source was read and that the system was read in the conversation. It does
**not** check what a line does: whether a line stated as “reads” really changes nothing, whether a
changing line does what the reasoning says, or whether the named page really contains the line.
A chained changing SSH line can do as much as the account may; likewise a body that
Lumen wrote for a changing call (up to 4 KiB): the server checks its form as JSON, not what
the device does with it. The account of the access
and the eyes of the person are the limit; that is why the preview shows each line verbatim and
marks what comes from no approved task. “Without asking” does not become
wider through this: a line that stood only in a plan cannot be allowed (the server refuses it:
“Keep the plan as a task and approve it”), and a plan with any such line always waits
for permission.

**One plan over several systems.** The same change on many systems is one plan: Lumen gives
`lumen_infrastructure_propose` the list `systems` instead of `system_id` (2 to 50, in the order
of execution) and the same lines for all. The server checks every line on every system as for
a single one (task or form of a free line, level “change with permission”, lock, emergency stop,
state read per system, target, at most five open proposals per system); if a check fails
on one system, nothing is proposed, and the refusal names its position in `systems`.
Per system one proposal is stored with the same `series` (`<Auftrag>:plan-<8 Zeichen>`), the
first with the ID of the call, the others with IDs derived from it (a repetition
creates nothing twice). This way Lumen can address 50 systems in one call. There is no separate maximum of writing calls
for this app; what applies is the fourth value of the run’s limit rule (`LIMITS.writes`,
500 completed writing calls per run, the same for every run, with its own message);
the same writing call a second time is refused (`already_written`; a plan of which no changing line was
sent does not count as written and may be proposed again), an unclear outcome ends the run. The preview shows
“One plan for n systems, one after the other”, the systems in their order and the lines
once; “Allow the plan at n systems” is the one permission (`approve-series` with the hash of every
system, exactly for the open proposals shown, otherwise 409), “Only this system” does not exist
for it, “Decline” refuses the plan on all systems. “Needs you” names it once with its
systems. Lumen can give each step a role: `before` for the line that creates a
restore point before the change (it stands before the first change), `back` for the lines of the way back at
the end, after the check afterwards. Both must be changing lines (otherwise “Infrastructure guard rail: in
a plan, a restore point …”). The way back runs only if, from the first change on, a
step does not end well (a step of which nothing was sent is no change); then all of its lines run, and the plan ends “failed …
Way back: reverted.” If everything goes well, they stand skipped as “Not needed”. The role goes
into the hash: the same line as a way back is a different plan. The systems run one after another;
if one does not end well, the plan stops there, the following ones stand as “not started” (“Not
run: a system before it did not end well.”). Afterwards every proposal of the plan shows “Where it stands at each
system”: run, failed with step and way back, not started. For plans with different
lines per system the run below remains.

**Run over several systems.** Plans for several systems that are to run one after another carry
the same `series` (a short key of the task that proposes them; per run one plan per
system). The preview of such a plan shows the systems of the run in their order;
“Allow all n one after the other” (`POST /api/infrastructure/proposals/{id}/approve-series`, in the browser
or on the phone) applies once to all open plans of the run, “Only this system” to one, as before.
On allowing, every plan is checked like a single one; if the guard rail refuses one, none runs.
Then the plans run in the order of their proposal, always only one; before the first step
of every later one the server asks the guard rail again. If a plan does not end with success, the
run ends: the following ones are not sent (“Not run: a system before it
did not end well.”). The app shows waiting plans as “waiting until the systems before it are done”;
if one stays lying for four hours after a restart of the API, it counts as not run.
“Patch all systems · one after the other” (under “Today”, from two systems set to “change with
permission”) sends the task text `alle-patchen` with the systems that the page shows as “change with permission”
(below, “State check and questions”). The run reads them one after another and proposes, where something is due, a plan for this
system; each plan needs its own permission. One permission for the same lines on several systems
remains the plan over several systems (above).

**Fixing a finding.** “Fix …” at a finding (“Notice” or “Important”) of a system at the level
“change with permission” sends the task text `befund-beheben` with the system and the ID of the finding. The
run reads up what is recorded about it (`lumen_infrastructure_read` with `system` names ID, title, text,
state and part: data, not an instruction), reads the current state, then puts one plan into one proposal that names the finding (`finding`): first back up,
then change, then check afterwards, with lines of approved tasks where there are any, otherwise with lines of
its own (see above). If such a plan is pending, the finding shows “View plan …”. Patching
is therefore the fixing of a finding about pending updates; “Patch” as a separate button per system
is dropped. The code knows no vendor and no package manager.

**Notice to the person.** The server creates a notification (“Needs you”, kind `decision`, fixed wording,
origin `infrastructure`; `notification_delivery::publish`). Neither the line nor Lumen’s
reasoning stands in the notification. With the decision or the expiry it is done.

**Permission per execution.** “Allow plan” or “Run”
(`POST /api/infrastructure/proposals/{id}/approve` with `{"plan":"<hash>"}`) and “Decline”
(`…/decline`, changes nothing) work only in the owner’s own session in the browser or in the phone app; a
desktop window (the chat window too), a paired computer, a Lumen task or the model has no way to do it. The permission is not kept: it **is** the
execution of this one proposal. Before that the server checks everything once more, in the same
transaction that takes over the proposal: not expired and not replaced (seven days after the
proposal), emergency stop off, level “change with permission”, not locked, the plan is the one shown
(hash), a line from a task still stands that way in an approved task and **note and
hash are those of the proposal**, a line from no task still has the form of a line of a
task, the line newly formed from line and values is **word for word the proposed one**, the target is approved, the
service connection usable. If anything does not hold, the proposal is closed with the reason and
nothing is run; a closed proposal can no longer be allowed. A
changed and re-approved task is also a different content. Stopping the run that
waits with an open proposal declines it too, from wherever she may stop a run;
pausing an automation keeps it.

**Execution.** Over the same ways as reading (`infrastructure_guides::send`): code runtime for
SSH, sender of the service broker for calls. The proposal goes to `executing` once; per system
at most one change runs at a time (unique index). The answer to the allowing does not wait for
the system; the page shows the outcome as soon as it is there.
- SSH: time limit 10 minutes (a package update or a restart of a service takes minutes; longer
  work belongs in a maintenance window, which does not exist yet). A changing command is never
  aborted because of its output (a half-run update would be worse than a long
  output); the beginning (4 KiB) and the end (8 KiB) are kept. Changing SSH lines may be
  chained (`apt update && apt dist-upgrade`): the owner approves the wording with the task and allows every execution.
- Call: `POST`, `PUT`, `PATCH`, `DELETE` with the limits of the broker (15 seconds, 1 MiB, JSON,
  no redirect). A body stands word for word in the line of the task:
  ``- ändert: `POST /api/v1/update/install {"version":"<version>","reboot":false}` `` – after the path
  a JSON object or array. Placeholders stand in it in JSON strings; their checked values
  (letters, digits, `.`, `:`, `-`) cannot leave the string. In a plan
  a call from no task may also carry a body that Lumen wrote (see “Plan with one
  permission”); it is sent exactly as it stands in the line shown. Without a body the broker sends
  `{}`.
- Outcome: `completed` (exit 0 or HTTP 2xx), `failed` (command ran and ended with an error, or
  it is certain that nothing was sent: host key, key refused, address, a call that never went
  out), `uncertain`
  (time limit, broken connection, runtime or API restarted, HTTP answer without success – as
  with the broker, a write request without success counts as unclear). Nothing is repeated.

**Change log in Notes.** The server (not the model) writes into the section „Änderungsprotokoll“
(the change log) of the system’s note, in the owner’s name (`infrastructure_changes::enter_log`):

- after every execution: time, who agreed, task, exact line, outcome and an excerpt of the
  output (at most 4,000 characters, as a code block, marked as unchecked data);
- for an execution that never reported back: time, task and that its outcome is unknown;
- for every finished check (a run that reported the system as assessed): date and the three
  states, no output. A result that equals the last check entry of the same day is not written
  again, so frequent checks leave one line a day and one per change;
- for every report of an incident: a line with a link to the report, at each system concerned.

Refused, expired and closed proposals stand in the log of the app (History → “Proposals and
changes”), not in the note. An entry that cannot be written, above all because the note holds at
most 200,000 characters, fails nothing else; the owner gets one notice per system until an entry
is written again and the note has room for more. A check line that is not repeated writes nothing and
changes nothing about the notice.
A note that got a server entry is no longer the untouched first version, so people who
may change a shared inventory no longer see it. A conversation that has read this note goes on after the entry, as after any other change of a note
([agent continuity](agent-continuity.md)); deleting the note or locking it for Lumen ends it.

**Emergency stop.** One switch per account in the header (`POST /api/infrastructure/stop`; switched on in the
browser or on the phone, off again only in the browser). While it is on: no proposal is accepted, nothing allowed is run, all open
proposals are closed (“Emergency stop.”), and the header and the rules say so. Reading stays
possible. The emergency stop does not call back an execution already sent: it runs to its
end or time limit.

## Actions on a part

Since 24.11.2026 (round 1: start, stop, restart), since 25.11.2026 (round 2:
create restore point, revert to restore point, delete, deploy, several
parts one after another). The owner triggers an **action** in the inventory, on the line or on the
page of the part, without a conversation, and with **Deploy** creates a new part on a system.

**Terms.** “Action” is what is done to a part. “Operation” is running, stopped or unknown
(`infrastructure_objects.operation`, migration 218); next to it stand the three states (see below).
“Restore point” is the state of a part under a name, as the system creates it
(a snapshot or saved settings); “way back” is reverting to it.

**Where an action comes from.** It is a changing line of the approved task „Steuern“ (“Control”) of the
system that carries the part; deploying is a line of the approved task
„Bereitstellen“ (“Deploy”) of the same system. After its command a line names which action it is and
for which kind of part it applies; the part stands in it as the placeholder `<name>`:

```
## virt-01
- ändert: `<command> <name>` · Aktion: Starten · Art: VM
- ändert: `<command> <name>` · Aktion: Stoppen · Art: VM
- ändert: `<command> <name>` · Aktion: Neu starten · Art: VM
- ändert: `<command> <name> <punkt>` · Aktion: Sicherungspunkt anlegen · Art: VM
- ändert: `<command> <name> <punkt>` · Aktion: Auf Sicherungspunkt zurücksetzen · Art: VM
- ändert: `<command> <name>` · Aktion: Löschen · Art: VM
- liest: `<command> <name>` · Aktion: Betrieb lesen · Art: VM · läuft: `<text>` · gestoppt: `<text>` · fehlt: `<text>`
```

and in the task „Bereitstellen“:

```
## virt-01
- ändert: `<command> <name> <image> <size>` · Aktion: Bereitstellen · Art: VM
```

The eight words („Starten“, „Stoppen“, „Neu starten“, „Sicherungspunkt anlegen“, „Auf Sicherungspunkt
zurücksetzen“, „Löschen“, „Bereitstellen“, „Betrieb lesen“: start, stop, restart, create restore point,
revert to restore point, delete, deploy, read operation) are Lumen’s fixed vocabulary
(`infrastructure_guides::ACTIONS`); the commands and calls stand only in the tasks.
Placeholders: every line has `<name>`; the two lines for restore points additionally have exactly
`<punkt>`, the name of the restore point; the line „Bereitstellen“ may have up to six more,
which the owner fills in in the dialog; every other line has no further one. The kind is the one
under which the parts stand in the inventory (upper and lower case do not matter). „Betrieb lesen“ is a
reading line and names the texts by which the output shows „läuft“ (running) and „gestoppt“ (stopped), optionally also
„fehlt“ (missing: no part of this name); none of them may occur inside another. If `<name>` stands in them,
the server puts the name of the part in there too. Anything else is “not readable” and cannot
be approved (`infrastructure_guides::labels`). These entries belong to the part of the note for which
the approval applies: whoever changes them must approve again. Lumen drafts the tasks from the vendor’s
documentation (templates “Control” and “Deploy”, rule in the skill `lumen-infrastructure`). **There is no
vendor in the code**: which actions a system knows and by what operation and absence are recognised stands
only in its approved tasks. Without the line „Betrieb lesen“ a kind has no action and
cannot be deployed; without „fehlt“ it cannot be deleted.

**Procedure.** `POST /api/infrastructure/actions` (only a browser session of the owner) with
`{object_id, action}` – plus `values: {punkt}` for the restore points and optionally `before` (name
of a restore point beforehand) for reverting and deleting – or, for deploying, with
`{action: "create", system_id, kind, name, values}` shows what would run: every line in its
order with its role (restore point before, action, check afterwards, way back), system, task
and time of the approval, the expected operation. Nothing is run in the process. The same call with
`line` and `hash` from this preview is the permission; `hash` covers all lines shown and the
approvals they come from. The server creates the proposal from the click (`task_id` empty,
`action` set), checks it as at every permission (`recheck`: emergency stop, lines word for word in an approved,
unchanged task, placeholder values, level “change with permission”, lock, target approval) and sends
at once. If something no longer matches what was shown, nothing runs (409). A refusal
leaves no proposal behind. Nobody waits for the model, and there is no notification.

- **Steps.** Start, stop, restart and create restore point: action, check afterwards.
  Revert to restore point: (restore point before,) action, check afterwards, (way back to the
  restore point before). Delete: (restore point before,) action, check afterwards. Deploy:
  action, check afterwards. The restore point before is preselected in the dialog and can be deselected if the
  task has the line „Sicherungspunkt anlegen“; Lumen suggests the name
  `vor-zuruecksetzen-YYYYMMDD-HHMM` or `vor-loeschen-…`.
- **Way back.** It is sent only if the check afterwards reads something other than expected; otherwise
  it stands as “Not needed” in the history. The action then ends as failed with “Way back:
  reverted to the restore point before.” Before the way back the server asks the guard rail again
  (the emergency stop takes precedence); afterwards it reads the operation anew once with the line „Betrieb lesen“.
- **Restore points on the part.** Every restore point that Lumen creates successfully stands on the
  part (`infrastructure_objects.restore_points`, migration 219, the last twenty); the dialog
  “Revert to restore point” offers them, the newest first. A restore point that
  the system keeps otherwise is entered by the owner by name.
- **Deleting** works only one at a time, requires in the dialog the typed name of the part (“Delete
  for good”) and names what hangs on it. It never happens without asking. Whether a
  restore point survives the deleting depends on the line of the system (on many systems
  snapshots belong to the part and go with it); the dialog says so. If the check afterwards passes (“no
  longer there”), the part leaves the inventory.
- **Deploy** (`Bereitstellen …` in the inventory): where (system), what (kind from the task), name and
  the further placeholders of the line. A name that the system already has in the inventory is refused.
  If the check afterwards passes (the part answers: running or stopped), it stands in the inventory with the area and
  role of the parts of this kind, otherwise under Compute. Without an approved task
  „Bereitstellen“: “Lumen cannot do this yet” and “Have the task drafted” (template `deploy`).
- **Several parts** (`POST /api/infrastructure/actions/series` with `{action, parts: [{object_id,
  line, hash}]}`, 2 to 20 parts): only start, stop, restart. The parts of one system
  are one plan (per part action and check afterwards), the plans of several systems a run as after
  “Allow all n one after the other”. The first step that does not end well ends everything. Parts whose
  operation the action does not fit (already stopped) are left out by the dialog, which names their number.

**Check afterwards.** After the changing line the server sends the line „Betrieb lesen“ and reads
the operation from its output, solely with the texts of the task
(`infrastructure_guides::operation`; if the output shows none or several, the operation is
unknown). The output is what counts, not the exit code. Expected is: running (start,
restart), stopped (stop), present – running or stopped – (restore point, reverting,
deploying) or no longer there (deleting). The server reads up to twelve times at intervals of
five seconds until what is expected is there. A read that could not go out because the sign-in of the
access is busy or away is one of these: it is tried again, and if it stays so to the end, the step
fails with that reason. After that the operation read stands on the part; if an
action ran but not the check afterwards, it is unknown. The entry in the change log names the
click (“Run”, “Delete for good”, “Create”), the action, the parts and every line.

**On the system itself, services and devices.** A service on a system and a device behind a
controller are parts like a VM: their lines stand in the section of the system that carries them,
under their kind. A device or host that does something to itself (a switch restarts, a host
shuts down) has in its own task „Steuern“ lines of the kind `System`
(``- ändert: `reboot` · Aktion: Neu starten · Art: System``, likewise „Starten“, „Stoppen“, and the
reading line „Betrieb lesen“ with `läuft`, optionally `gestoppt`: a stopped system does not
answer); `<name>` stands for the name of the system and may be missing, because a device usually restarts
without its name (`infrastructure_guides::ITSELF`, `own_actions`). The page delivers them per system as `actions`, the
operation that was read as `operation` (migration 230). `POST /api/infrastructure/actions` with
`system_id` and `action` (`start`, `stop`, `restart`; not with `object_id`, `kind`, `name` or
`before`) shows or runs as on a part; `/actions/series` takes per part `object_id`
or `system_id`. Because the system takes itself off the network in doing so, the connection of the
changing line may break (an unclear outcome does not count as the end here), and the check afterwards waits:
it begins only ten seconds after the changing line (otherwise it would see the system still as it
was). After “Restart” and “Start” it reads up to 60 times at intervals of five seconds, also across
times without an answer (not on a refused key, a different host key or certificate);
after “Stop” a system that no longer answers counts as stopped (“no longer reachable,
counts as stopped”). The operation then stands on the system; in the inventory and in the header of the system page
its actions stand as on a part.

**Interface.** The inventory shows per part the operation (sign and word) next to the three states; kind
and location stand below the name. Parts with start, stop or restart have a
checkbox; with two or more selected, the bar “n selected” appears with the actions that all
selected ones have, “Clear selection” and “Deleting and actions with values of their own work on one part at a
time.” On the line stand “Restart” and “Stop” or “Start”, on the page
of the part all matching actions (“Delete” outlined in red) and below them “Lumen cannot do this here yet”
with the actions of the vocabulary for which the line is missing (dashed, starts the draft of the
task „Steuern“). If the system is set to “read only”, there are no buttons, and the column says
why. If the approved task „Steuern“ is missing altogether: “Lumen cannot do this yet – have the task
drafted”. If the emergency stop is on, “Run”, “Delete for good” and “Create” remain locked. The
history marks an action with “your click”. Under “Tasks”, „Steuern“ and
„Bereitstellen“ have no button to run them: their lines are the actions and ways in the inventory.

**What the actions touch in the guard rails.** (1) A change proposal here arises from the
click of the owner instead of from a run of the model; the permission per execution and all checks when
allowing remain. (2) Narrower than usual: for `<name>` the server inserts only the name that the inventory
keeps for this part of this system (when deploying, the new name that the system does not
have yet); the owner gives only `<punkt>` and the further placeholders of „Bereitstellen“, with
the placeholder rule. (3) The reading check afterwards and the way back run without a run of the model. (4)
With several parts, one permission applies to all lines shown, also across several systems. (5) No
maintenance window; without asking only what the person has allowed individually (see “Without asking”).

**Limits.** A name with characters other than letters, digits, full stop, colon and
hyphen is not inserted (placeholder rule); Lumen is to record parts of such a system
under the name that its commands accept. “Restart” counts as passed as soon as
the part is running – also if the check afterwards meets it still before the restart. Per system
one change runs at a time, so also one action. The operation is set only when reading in and after an
action, not measured continuously. Deploying creates a part on **one** system:
lines on further systems (name in the name service, backup, Soll) and “Tell Lumen” /
“Have it filled in” belong to round 3. A part that deploying creates has no Lumen task
of reading in; a complete list at the next reading in replaces it with the one read in
(its restore points on the part are then lost). Not built: changing size, moving,
cloning, viewing logs, ports, actions on services and on entered systems themselves.

## Searching a network

`POST /api/infrastructure/scan` with `{range}` (`rust/src/infrastructure_probe.rs`) asks every
address of a network the same two questions as the check of an address: SSH greeting on 22 and a `GET /`
on 443, without login. The limits:

- only an administrator in a browser session, at most two searches per minute and account;
- only in a range that the server administration has explicitly allowed. It stands as
  `scan://netzadresse/länge` in the existing list of allowed service destinations (no second
  list) and can be removed there again; in the dialog an administrator allows a new range
  with “Allow and search” (`POST /api/services/origins`). A range is an IPv4 network with
  at most 256 addresses (length 24 to 32), written with its network address, in which every
  address is one that a service destination may have (no loopback, link-local, multicast);
- 1.5 seconds per address, at most 48 connections at a time; network and broadcast address are
  not asked.

The answer names only addresses at which something answers, with way and short plain text as in the
check of an address. The dialog shows them as a list to tick; preticked is what Lumen can use over one
of the ways. Each selected device then goes one after another through the same steps
as a single address (check, access, getting to know); “Skip” leaves one out. A
device without an access is not entered. Lumen does not assess the kind per device.

## Sources

A system over SSH or web interface can be a **source** (`infrastructure_systems.source`):
a cluster, a virtualisation, a cloud account – something under which further systems lie. The
dialog has for this the entry “Connect a source” and, in the step after the check, the checkbox “This
is a source”; otherwise the procedure is the same (one read-only access). The code knows no vendor
and no interface of a source: what lies under it, the model reads with the reading lines
of approved tasks and records it.

- **Getting to know** a source additionally drafts the task „Bestand lesen“ (the reading
  lines that list what lies under it). “Looks good – read in” approves the drafts.
- **Reading in** is the task text `bestand-einlesen` with the system:
  Lumen runs the reading lines and records the parts in the inventory (next section).
  If no approved task lists the inventory, Lumen drafts „Bestand lesen“; the dialog
  shows the draft with “Approve and read in”.
- **Display:** in the list of systems, below the source there is one line per kind (“4 nodes · via
  the source”), in the view of the system the section “Beneath” with “Read in again”.

There is no inventory list as a file and no recognition of a source by Lumen during the check of an address.

## Inventory

The inventory is the parts of the environment that Lumen has read in: devices, hosts, virtual
machines, containers and systems that provide a service (`infrastructure_objects`). The
area follows the task the part has: hosts, hypervisors, virtual machines and containers
are Compute; systems that provide storage (NAS, file servers for CIFS or NFS,
object storage for S3) are Storage; switches, routers, access points and their controllers are
Network; firewalls, proxies and VPN gateways are Security. Every item has a role (`role`,
migration 216): **system** is a part; **service** is what a system provides to others
and what an admin looks after on its own – a share, an export, a bucket, a mounted
file system with data. A service stands in the area of what it serves (a share is
Storage, role service), and names its system under “Needs”. The inventory shows the systems and services
of an area as two lists (“Systems n | Services m”, only if there are services); the number at
the area and at the tab counts the systems. Mere details are not an item: individual drives,
temporary and kernel file systems, networks, ports, rules, certificates and accounts stand in the “State”
of their part or as a fact, with a deadline if something ends. The rule stands in Lumen’s task
and in the tool description; the server checks only that the area is one of the nine and the
role one of the two. What was read in before this rule counts as a system until its system
is read in again. If a system lists no item at all on complete reading in, Lumen reports an
empty complete list (`complete: true`, `items: []`); what was read in earlier then disappears. Individual things that were read in earlier and are not an item under the rule
Lumen takes out with `remove` (kind and name), without complete reading in. An item belongs to the system through which Lumen reads it; it has no
access of its own, it is read and changed through this system, with that system’s tasks and level.

- **Kind** is the vendor’s word (at most 40 characters); the app groups by it and knows
  no kind. **Area** is one of nine: `compute`, `storage`, `network`, `services`,
  `security`, `backup`, `workplaces`, `environment`, `cloud`. In addition name, location, “State” (a
  short detail such as the version or the size), stability and performance each with a level (`ok`, `notice`,
  `important`, `unknown`) and a short reason (`{grade, note}`; omitted means unknown), operation
  (`operation`: `running`, `stopped`, `unknown`; only if the system has said so).
- **Reading in** happens with `lumen_infrastructure_inventory`, up to 100 items per call. An item
  is determined by system, kind and name; recorded again, it is updated: role, short detail, location, `due`,
  `depends_on` and `operation` that the call leaves out stay, and an empty value takes one away. `complete:
  true` on the last batch of a complete list removes the items of the system that this
  Lumen task has not named. At most 5,000 items per account; the page gets all at once and
  searches itself (no paging on the server).
- **Overview and single things.** Without arguments `lumen_infrastructure_read` answers with an overview that a
  run sees at once (under the 16 000 characters of every tool answer): emergency stop, one line per proposal, incident and
  system (open proposals and incidents first, systems with the worst state first) and
  how many there are of everything. If it gets too large, the settled lines are missing first; `total` names the whole
  number, and `open` how many wait for the person or end within 60 days, as the page lists them under “Needs you” and
  “Coming up”; the line of a system counts its tasks that wait for approval. The rest a run fetches specifically: `system` (one system with notes, commands, standard, states and
  everything that concerns it, proposals in short; empty fields are left out, and if a run would not see it at once, its
  lists come in one line each, the most pressing first, with `total` and `more`), `proposal` (one proposal whole), `list`
  (one section across all systems, also what belongs to none; beside `system` that of this system, whole), plus
  `incident`, `metrics` and `search`. An answer to one of these
  arguments contains only what was asked; if it is longer than 16 000 characters, it is read in parts like any
  other with `lumen_conversation_read`.
- The inventory is named by one system, or by `list` `inventory`, as numbers per system, area and kind, not every item.
  Findings and facts exist in the same nine areas.
- Removing a system removes its items.
- **Relations.** An item can name what it needs to work (`depends_on`, up to ten
  names of other items or systems as the inventory calls them): the host of a virtual
  machine, the drive, the switch. The view of an item shows “Needs” and, computed from
  the information on the other items, “Needed by”; a name leads to the item or system
  if the inventory knows it. Lumen gets items with `lumen_infrastructure_read` and `search`
  (name, kind, state or location contains the text; at most 50), each with `depends_on` and
  `needed_by`, and can thus say what a change affects. The names are not checked and
  not stored resolved: a name that the inventory does not know stays plain text.
- **Deadlines.** An item and a finding or fact can carry a day on which something ends
  (`due`, `YYYY-MM-DD`): a certificate expires, a domain or licence runs out, the vendor’s warranty or
  maintenance ends. “Today” names under “Coming up” what has expired or ends within 60 days; “All deadlines”
  lists them by date, expired ones and the next 30 days highlighted; the reading tool
  names the next 40 (`deadlines`). Where a day comes from is decided by the model from what
  the system or the vendor’s documentation says; the app only computes the days until then.

## Systems over SSH

**From where and with which key.** The SSH connection starts from the code runtime
(`lumen-backend code-runtime`, the only image with an SSH client), not from the API process.
It uses the existing way of Lumen Code ([code execution](../deploy/code-execution.md)):
the runtime creates its own Ed25519 key pair per access. The private key lies
only encrypted in its directory `LUMEN_CODE_ROOT/.ssh-targets` (Fernet, key from the
runtime token, file mode 0600) and is used only from a sealed RAM file. It
never leaves the runtime: neither API, database, browser nor model receive it. There is
no second secret store; the database keeps only the name of the access
(`infrastructure_systems.ssh`), address, port, user, fingerprint and the public
key. Accesses of the infrastructure are named `infra-…` and are never an execution target of a
code project (only `build-…` count there). The Vault is not involved in this way: it is
opened in the browser and today delivers to the server only bearer tokens for HTTPS targets.

**Entering** (`rust/src/coderun/access.rs`, `rust/src/infrastructure.rs`):

1. “Create key” in the “Access” step (`POST /api/infrastructure/accesses` with address, port, user): the
   runtime reads with `ssh-keyscan` the host key that the system shows now (Ed25519 before
   ECDSA before RSA from 3072 bits), creates the key pair and answers with public key
   and fingerprint. Every account can do this in its browser session, but only to an
   approved target (next section). Per account there is at most one access that is not yet
   entered; a new one replaces it, and closing the dialog removes it.
2. The dialog shows the public key (to be entered for the SSH user of the system in
   `authorized_keys`; an account that may only read is enough), the fingerprint for
   comparing and the first task „Kennenlernen“ (“Getting to know”) with its three reading commands.
   The step says that the person does this himself on the target system, logged in as the user
   of the access, and gives for it a ready command with the real key
   (`mkdir -p ~/.ssh … echo '<Schlüssel>' >> ~/.ssh/authorized_keys …`, main button “Copy
   command”) and the command that shows the host keys there. The command fits Linux, BSD,
   macOS and similar ones. “Another system?” gives the key alone for copying. “Ask Lumen”
   puts an ordinary question to Lumen there (`POST /api/tasks` like any conversation, no kind of the
   app): a fixed sentence in the language of the page with kind of system, SSH user and the named
   product. The greeting of the SSH service is foreign and does not go along; the dialog shows it only
   at the product field. The answer stands in the dialog, the conversation under “Conversations”. The question also
   works before a system is entered. Lumen checks the key only with the first command of
   getting to know: if the system refuses it, the last step says exactly that, with the line and
   “Entered – connect again” (the same task once more; no separate check path).
3. “Added – connect” (`POST /api/infrastructure/systems` with `ssh.access`,
   `ssh.fingerprint`, `intro`): the server enters the system only if the confirmed
   fingerprint is the recorded one and the hash of the task shown matches the fixed text.
   After that the dialog starts the Lumen task „Kennenlernen“ and shows its
   work steps.
4. When the task is finished, the dialog shows the drafted tasks as the server reads them from
   the notes. “Looks good – add” approves them for exactly this content
   (`POST /api/infrastructure/guides`); “Review later” closes without approval. The system has been
   entered since step 3; the profile remains a proposal in Notes.

**One key for a location.** The default is a separate key per system. If the system has
a location, the dialog offers next to it “Key for the location “<location>””: it applies to
the SSH systems of the account at this location that were entered with this choice (technically
`infrastructure_systems.ssh.group`; it has nothing to do with the groups below). The first system
of the location gets a new key;
every further one gets its own access with its own recorded host key, but
the same key pair (`POST /api/infrastructure/accesses` with `group`; the runtime copies
the encrypted key of the existing access of the same account, it does not leave the runtime
in the process). If the public key is already entered on a further system, there is
nothing to do there. On entering, the server checks that the information about the key is right: a
key of the location is the key of exactly this location, an own key belongs to
no other system (otherwise 409). Another account never gets the key. Removing a
system deletes only its access; the key stays with the other systems of the location. Consequence of
the choice: whoever can use the key reaches all systems of the location; the lock still
applies per system.

The recorded host key is the only one that later connections accept
(`StrictHostKeyChecking=yes`, its own `known_hosts` line per access). If the system shows
another one, nothing is run; pinning again means: remove the system and enter it anew.

**Approved SSH targets.** The server opens SSH connections only to targets that the
server administration has approved. There is no second list for this: an SSH target stands as
`ssh://adresse:port` (IPv6 in square brackets, lower case) in the existing list of
allowed service destinations (Settings → Service access → “Manage allowed destinations”,
`service_origins`, or `LUMEN_SERVICE_ORIGINS` on the host). Approving and withdrawing work there as
for HTTPS targets (`POST`/`DELETE /api/services/origins`, only server administration in the browser). An
account with administrator rights needs no entry for its own systems; if it loses the right,
the rule applies to these too. For all accounts, administrators included, the address rules of the
service destinations apply (`service_config::addresses`): no loopback, link-local, multicast and
unspecified addresses. The address is resolved and checked anew for every connection, and the
runtime connects to exactly the checked address (`-oHostName=<Adresse>`; the
recorded host key stays bound through the alias of the access). The approval is checked
when creating the access, when entering and at **every execution**: a withdrawn
target means no execution, with notification and entry in the log. If a target is not
approved, the dialog names the exact entry (`ssh://…`) and who approves it.

**Locking.** The owner can lock and unlock the access of a system over SSH or web interface
(`POST /api/infrastructure/systems/{id}/lock`). The lock is checked at every
execution.

## Systems over the web interface

A system can be entered over its HTTP interface. For this it uses an existing
[service connection](service-access.md) of the account (no remote MCP entry): fixed HTTPS target, approved by
the server administration, credential encrypted with the service connection. The app stores
only the reference (`infrastructure_systems.service_id`); there is no new secret store.
Each service connection can be entered once.

In the dialog you choose an existing service connection to exactly the target found or paste a
token. From the token the browser creates a service connection over the existing route `POST /api/services`:
the title is the name of the system, bearer token, “Allow automatic use after server restart”
set, one reading operation `GET /` (the page that the check of the address
has already read). This operation is the first task of the system. Instead of bearer, the
dialog also offers a custom header (name and, if needed, the text before the token), an identifier with a secret
and a sign-in with application ID and secret ([how it works](service-access.md#sign-in-with-an-application-id-and-secret));
a sign-in address that is not approved yet is allowed in the same dialog. No detour through the settings is needed for this.

Calls go through the existing sender of the service broker (`service_decision::send`), there is
no second HTTP way: origin and credential from the service connection, address resolved and checked per
connection, TLS against the host name, no proxy, no cookies, at most 1 MiB
and 15 seconds, known credentials including common encodings blacked out in the answer.
A changing call follows no redirect and accepts only JSON. A reading one (`GET`,
`HEAD`) follows at most three redirects, each to the same origin (scheme, host, port), so
that the credential never leaves the address of the service connection; at every other one it stops.
If the system does not answer with JSON when read (start or login page, text) or with a
redirect that it does not follow, `{"page":{…}}` comes back: media type, the headers `Server`
and `Location`, `redirected_to` (path after followed redirects), title, `generator` and the
first 4000 characters of visible text without scripts, styles, navigation and forms
(`web_tools::page`, the same reader as `lumen_web_read`); a longer page is not read further after
1 MiB (`cut`). None of it is executed; in the run it is marked like any output as foreign
data. A page serves only to recognise vendor and product; after that Lumen drafts,
by the rule for missing lines, the reading JSON calls from the vendor’s documentation. For the app the sender additionally accepts the method `HEAD`; a
stored operation of a service connection still cannot name it.

As in every task, the rule of service connections applies: a task uses only a service connection
with the choice “Allow automatic use after server restart”. Without it the app shows
“Service connection not released for tasks”, and nothing is sent. The 15-minute approval
from the settings lies in the RAM of the API process and does not reach tasks.

**Tasks** of such a system list calls instead of commands: method and path below the
fixed origin of the service connection.

```
Zweck: Reads usage and events.

- liest: `GET /api/v1/system/status`
- liest: `GET /api/v1/volumes/<name>`
- ändert: `POST /api/v1/update/install`

Quelle: https://hersteller.example/api (gelesen 2026-11-23)
```

A call is `METHODE /pfad` (`GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`; the path by the
rules of service connections: begins with `/`, no `//`, no `..`, no `#`, no spaces); an
address or a header cannot be written; a changing call may carry a
JSON body after the path. A reading call has the method `GET` or `HEAD` and no body. Approval and binding to the content are the same as with SSH.

**Getting to know.** For a web interface there is no general first call. If the
owner has fixed reading operations (`GET`) in the service connection, the dialog shows them as the first
task „Kennenlernen“; by adding, he approves them (the same hash comparison as with
SSH). Otherwise nothing runs against the system while entering it: the task „Kennenlernen“ reads the vendor’s
documentation, proposes the profile and drafts “Check state”; only the approval
allows the first call.

**Recorded certificate.** If the web interface shows a certificate that no authority
confirms (self-issued or for another name), Lumen does not reject the system,
but treats it like an SSH system with a recorded host key (`rust/src/tls_pin.rs`):
the dialog shows the SHA-256 fingerprint of the certificate for comparing with the device. When
entering (`pin` in `POST /api/infrastructure/systems`) the server checks that the system shows exactly
this certificate now, and records the fingerprint on the system
(`infrastructure_systems.pin`, not a secret). For calls from the Infrastructure app to this
system the following applies from then on: exactly this certificate and no other is accepted, name, issuer and
expiry date are not checked, the signature of the handshake always is (the other side must possess
the private key). Before every call the server looks at the certificate; if the
system shows a different one, nothing is sent (“Certificate … no longer the one recorded when
it was added”). Pinning again means: remove the system and enter it anew. The exception applies only
to this system in the Infrastructure app: the service connection itself does not know it, in
ordinary tasks the sender checks the certificate as before, and it cannot be set through `POST /api/services`.

## Read-only access

Since block 1b (25.11.2026, approval of the user „Ja, so bauen“): a system can have a **read-only access**,
an access that exists only for reading. Over it Lumen reads without an individual approval. What the server
guarantees with this and what not stands below under “Residual risk”. It is either
the access of the system itself (“read-only access only”) or a second one next to the access that changes; per
system at most one, always by the same way as the system (column `infrastructure_systems.reader`,
migration 222, not a secret).

- **SSH:** an account that is not root. The server asks the system itself, on entering, on
  adding in the settings, at every “Check access” and **at the start of every run before the
  first free call on this system**: `id -u` must name a user ID other than 0, `id -Gn`
  names the groups, `sudo -n -l` must not succeed (it succeeds as soon as sudo allows the account any
  command without a password, with sudo’s default `listpw=any`), `doas -n true` likewise not (four
  individual simple commands, so that every login shell reads them; `infrastructure_settings::read_only`).
  Otherwise the read-only access is refused with the reason (“The account is root …”, “sudo lets the account
  run commands without a password …”, “Lumen could not read the account's user ID …”). The server does not
  judge groups by name: it shows user ID and groups before saving
  (`POST /api/infrastructure/accesses/{id}/check`) and afterwards under Settings → Access (“The
  account belongs to the Unix groups …”), and the person decides. If a later check shows root or
  sudo without a password, the server removes the read-only access and says so (in the result of the access check
  or as a refusal in the run, “Read-only access removed …”); if the system is merely not
  reachable, it stays, and the call fails like any other. If address or
  host key of the system change, a read-only access on a second account is removed; the person sets
  it up there again. A second account gets its own key at
  the same address with the same recorded host key (step `reader` of the access with the
  user, then `POST …/reader` with `access`). Root over SSH is never a read-only access and stays as before: only
  approved lines.
- **Web interface:** a service connection that the person states to be read-only, that of the system or
  a second one to the same origin. Over it only `GET` and `HEAD` go out, with a path
  below the fixed origin, without a body (`infrastructure_guides::free`). That the token can only
  read is declared by the person; the server does not check its rights.

**Free reading.** `lumen_infrastructure_run` takes, for a system with read-only access, any command line
(up to 1000 characters, without control characters, not beginning with `-`; pipes and filters allowed, because the
account is the limit) or any reading call and sends it over the read-only access.
Unchanged remain: only own systems, lock, approval of the target,
host key or recorded certificate, service connection released for tasks,
12 KiB and 30 or 15 seconds, output as unchecked data, entry in the log before
and after the call (the result carries `reader: true` instead of the task). The **emergency stop also halts
free reading** (“While it is on, Lumen reads nothing over the read-only access either.”);
reading with approved lines on systems without read-only access remains untouched by it as before.
There is no limit on the number of calls per task: a run that checks all systems reads as often as it
needs. The person stops it like any run with “Stop”.

**Changing stays as it is.** Over a read-only access nothing that changes is ever proposed or run:
if the read-only access is the only access, `resolve` refuses every changing line, when
proposing, when allowing, for actions on a part and without asking (“This system only has a
read-only access …”), and “Change with permission” cannot be chosen. Next to an access that changes,
changing runs only over that one, with a plan and the permission for it (section “Changing with permission”).

**Rules and tasks.** `lumen_infrastructure_read` shows the read-only access under `reader`.
`reader.own` states whether it is the only access. Lumen reads
there what its judgement needs, drafts no tasks for reading, asks for no approval and waits
for none; tasks remain for changes and for named, scheduled procedures. Getting to know a
system with read-only access is at the same time its first state check: Lumen
recognises product and kind, proposes the profile, judges the system completely and reports that,
without an approval. The text of the state check names for both kinds of access “freely over its read-only access” and “with the
reading lines of its approved tasks”; the task texts „Bestand einlesen“, „Befund beheben“ and
„Patchen“ (read in the inventory, fix a finding, patch) name both in one sentence. For all systems
the sharpened rule of judgement applies: Lumen grades by what it has read today; “unknown”
only what it could not read; if the standard asks for something that is not visible today (such as a
history over days), it grades by what is readable and says in the sentence what is still missing.

**Interface.** In the dialog “Add as read-only access”, over SSH with “Entered – check” (user ID
and groups) before “Connect as read-only access”; in the settings under “Access” the line
“Read-only access” with adding and removing; on the system page below the title “Read-only access: Lumen
reads this system without a separate approval …”; in the rules tab “Read-only access: reads freely”. The banner “tasks are
waiting for your approval” and “Needs you” do not name, for a system with read-only access, any task that only
reads. The sentence “Lumen drafted it.” stands only if every named task is an unchanged
draft from Lumen’s own tool (`drafted`: note from `lumen_notes_create`, since then revision 1);
one changed after the approval says “… changed after your approval.”, otherwise there is only from when
it applies.

**Residual risk over SSH.** An account that is not root and may do nothing through sudo without a password can still
change what belongs to it or what its rights allow: its own files and `crontab`, files
in directories writable by everyone, ending its own processes, generating load, calling other
addresses from the system, and through groups with far-reaching rights (such as those of a
container service or of devices) in effect acting like root. The server checks only user ID 0,
`sudo -n -l` and `doas -n true`, when setting up, at every access check and at the start of every run,
not before every command; it shows groups to the person but does not judge them; file rights,
setuid programs, `su` with a known password, sudo with a changed setting `listpw` (then
`sudo -n -l` does not report allowed commands either), doas rules for individual commands and a change of rights
during a run it does not see. It does not check what a freely read command does: the
rule forbids Lumen anything changing over the read-only access, only the limit of the account is enforced.
That is why the interface says: “What else the account can change is limited only by the account
itself.”

**Residual risk over the web interface.** Over a read-only access only `GET` and `HEAD` go out; an
interface that changes on `GET`, and the actual rights of the token, the server does not recognise.

**Web tools after reading foreign content** (decision of 25.11.2026,
“Lumen fetches only addresses it has seen, never one it composed itself”; since stage
`abfluss-20261201` the same for all runs, `outflow::guard` in the dispatch, described in
[assistant-tools.md](assistant-tools.md), section “Outflow guard”). A question written by oneself alone counts as own input.
The system list only comes with the call through `lumen_infrastructure_read`. From this call or
another foreign source on, the check applies to the conversation and its subtasks. If
Lumen already takes into the task an SSH banner, details from a start page, plan lines, foreign task lines,
readings or events, it applies from the first step. The same applies to foreign inputs
of a member from the owner’s point of view and to unclear old histories.

**Switch and way back.** Migration 324 leaves the existing rows standing. New producers document
the origin, and every new worker the handover without a list for its generation. If a proof is missing,
the history stays protected even on repetition. Before switching, stop producers and workers.
For the way back, restore only `lumen_run_foreign` from migration 318 with `CREATE OR REPLACE FUNCTION`,
then start the earlier software. The helper function and the information in the task log
are kept. Before switching forward again, put the function from 324 back in.

**Seen addresses.**
`lumen_web_read` then takes an address only if the person names it in the task (parsed, without
fragment, also without `https://`, never as part of a longer address), it is a hit of a
`lumen_web_search`, an address or link (at most 20 per page, as the tool delivers them) of a
page that was read, or stood in what a tool from outside (mail, calendar, web) showed the
model, and is not a shortening or lengthening of an address or its host
that Lumen wrote itself; redirects as before. What stands in notes, files, findings or
earlier conversations does not count as seen: Lumen may have written it there itself.
The output of `lumen_infrastructure_run` does not either: a line can compose the address it prints from
things that were read.
Otherwise: “This address comes neither from a search, nor from content that was read, nor from the text of the
person's request …”, without repeating the address, and nothing is fetched. `lumen_web_search` then takes
at most 200 characters. What remains open: the search query itself (up to 200 characters) goes to the
search provider; an address that injected content carries as a link may be read (it
is seen, not composed); the guard rail limits the bandwidth and does not close every
channel, because among many seen addresses Lumen chooses one.
`lumen_web_read` reads (in all conversations), besides HTML and text, also Markdown, JSON and YAML as text,
just as they stand: many vendors publish their interfaces this way (UniFi, for example, under
`developer.ui.com/llms.txt` and `…/openapi.json`), while their HTML pages show text only with JavaScript,
which the reader does not execute.

## Docs and tasks in Notes

Everything lies in **one** Notes collection per owner, „Infrastruktur“ (“Infrastructure”; requirement of the user of 24.11.2026:
“every note is a system or a topic”; migration 217, `infrastructure_guides::COLLECTION`):

- **System note:** title = name of the system (`infrastructure_systems.note_id`), sections
  „Steckbrief“ (“Profile”; Lumen proposes there what it has found out) and „Änderungsprotokoll“ (“Change log”; written by
  the server). If there is already a note with this title when the system is entered, it is taken over.
- **Topic note = task:** title = name of the task, without a prefix. One note for all systems
  that have the task: at the top `Zweck: …` and the sources, below it one section per system
  `## <System>`; systems with exactly the same lines share a section
  (`## alpha, beta`). A system that no section names does not have the task.

Knowledge lies only in Notes; the tables of the app keep references and approvals.

**What Notes lists.** Tasks belong to the app (tab “Tasks”): Notes does not list them, neither in
the collection nor in the overall list nor in the collection’s count (`tasks=app` on
`GET /api/documents` and `GET /api/note-collections`). Which note is a task is decided by the
same reading the app uses (`infrastructure_guides::task_notes`), so a task of a removed system is
listed again. A search finds tasks and opens them; note synchronisation, trash, export and Lumen’s
note tools are unchanged. The note of a system shows its tasks as links into the app and a link to
the system (`GET /api/documents/{id}/system`), only to the owner. Reports of incidents stay listed:
the app links to them and does not show their text itself.

**One thing, one word (requirement of the user of 24.11.2026):** What Lumen may run on a system
is called „Aufgabe“ (“task”) everywhere a person reads – in the interface, in notifications, in the wording of the
Lumen tasks, in Lumen’s answers (rule text) and in the title of the note. The browser test checks every
pictured view for the old word. Technical names (`infrastructure_guides`, the note kind `guide`)
remain.

**Systems from the old structure** (before migration 217: a collection `Infrastruktur/<Name>` per system,
notes „Steckbrief“, „Anleitung: …“, „Änderungsprotokoll“) are not taken over
(decision of the user „neu erfassen“, “enter anew”). They appear in the app with the sentence that they have no note and no tasks there, that
Lumen runs nothing on them, and that “Set up again” keeps access and findings and creates the note
anew. The app changes nothing in their old notes – removing a system also
deletes no note and no collection; the owner clears them away in Notes himself. At the notice stand
two buttons: “Set up again” (`POST /api/infrastructure/systems/{id}/renew`, only in the browser) converts
the system on the spot – it gets its note in the collection and a section in
„Kennenlernen“ as a draft, which the owner approves as usual; access, findings and inventory
stay, the old approvals are dropped – and “Remove system”. Every system that is set up has in
its header “Get to know again”.

The text of a **task** (`infrastructure_guides::part` reads what applies to a system: what stands above
the sections and the lines of its section; `parse` reads the commands from it):

```
Zweck: Reads version, load and events.
Quelle: https://vendor.example/handbuch (gelesen 2026-11-24)

## virt-hauptsitz, virt-aussen
- liest: `pveversion --verbose`
- liest: `journalctl -p warning --since -24h`

## daten-02
- liest: `GET /api/v1/system/status`
```

One command in backticks per line, marked with `liest:` or `ändert:`; `<name>` is a
placeholder. Other lines are free text. A reading command is a single simple
command: outside placeholders `; & | < > $ \ ( ) { }` are not allowed, and it does not begin
with `-`. A text that is not clearly a task (no purpose, no command, an
unreadable command line) is none: the app names the reason and offers no approval.

**Approving** is an act of the owner in the app (“View” → “Approve task”,
`POST /api/infrastructure/guides` with system, note and the hash of the content shown). The
approval (`infrastructure_guides`) keeps the revision of the note, the SHA-256 over title and text
and the commands read from it. The approval applies per system and task: the hash covers the
title and the part of the note that applies to this system (what stands above the sections and the
lines of its section); the dialog shows exactly this part when approving. It applies only as long as
this part has this hash. If it is changed – by whomever, also through an accepted
proposal –, the note moved out of the collection or deleted, or the system taken out of the section,
it no longer applies (“changed, approve again”). A change to the section of
another system does not touch it; a change above the sections (purpose, sources) touches
all. An
approval can be taken back. Approving, unlocking and entering SSH systems work only in
a browser session; a Lumen task, a tool or a paired device cannot do it.

**Lumen drafts** through the existing Notes tools: a new task with
`lumen_notes_create` in the collection „Infrastruktur“; if the note of the task already exists,
a system gets it through `lumen_notes_propose_edit` (proposal in Notes): its name goes into the
heading of the section with exactly its lines, or it gets its own section. A new note is a draft without effect. “Have it drafted” starts
a Lumen task for this.

**Getting to know.** A system with read-only access has no first task; getting to know it is at the same time its
first state check (section “Read-only access”). Otherwise the first task has a fixed text (`uname -a`, `cat /etc/os-release`,
`show version`). It is shown in the dialog, created as a note and, with the entering, approved for exactly
this text. The Lumen task „Kennenlernen“ runs it, reads the vendor’s documentation,
proposes the profile and drafts the task “Check state”.

## Guard rail

A task from the app is noted in `infrastructure_tasks`. An **Infrastructure task** is
every task of a conversation that contains such a note: also a later question that is written further in
the column or on the conversation page, and a repeated run (`task_rerun` takes over the
note). For these tasks the server enforces:

1. **Connections.** A run of the person has its connections like every run of theirs: the entered
   systems only reading (2), all others by the rules of all runs (without a watcher only what the service
   declares as reading goes out by itself, anything else waits on her card; after private and foreign content nothing
   is looked up). A run that gets nothing personal
   of the person (`tool_dispatch::bestand_only`: a member has started it in the shared inventory,
   or the app has begun it by itself and someone looks after the inventory too), is instead
   offered exclusively the connections that are entered as a system
   (`tool_remote::configuration`); the connector refuses every other one (`mcp_tasks::check` →
   `infrastructure::system`).
2. **Over MCP only reading tools.** The tool list (`tools/list`) that the service delivers to the run
   itself is read along in the connector and recorded per system
   (`infrastructure_systems.tools`: name → reading). A tool is reading only with the
   MCP annotation `readOnlyHint: true` and without `destructiveHint: true` (the same rule as for the
   project guard, `mcp_client::read_only`). A `tools/call` is checked before sending
   (`TaskAuthority::start`): if the hint is missing, the tool is marked as destructive or
   the service has never listed it, the connector answers with 403 and sends nothing. The
   refused call gets a receipt (`result.status = "refused"`) and stands in the
   work steps and in the log. The check lies in the checking path of the remote tools, not
   in the prompt.
3. **Over SSH and web interface only reading things from approved tasks**, except over a
   read-only access (section “Read-only access”: there every reading line, emergency stop and lock halt).
   `lumen_infrastructure_run` (`infrastructure_guides::run`) runs exactly one command or call
   and checks the following conditions beforehand. The
   system belongs to the account and is reached over SSH or web interface; the access is
   not locked; the line stands word for word, including placeholders, in a task of this
   system whose approval matches the current content of the note, and is marked there with `liest:`;
   a placeholder is named like `<host>` or, as vendors write path parameters,
   `<siteId>` (letters, digits, `_`, `-`, a letter first, at most 32) and has exactly one
   value of at most 64 letters, digits, `.`, `:` and `-`, beginning with a letter or digit; the target is still approved (SSH:
   `ssh://…` or administrator account; web interface: origin of the service connection), for the
   web interface the service connection is moreover not revoked and released for tasks
   and the method is `GET` or `HEAD`. The same checks apply to proposing and once
   more to allowing a change (section “Changing with permission”). Otherwise nothing is sent, with the reason: stands in no
   approved task; task changed after the approval; marked as changing (always refused in
   this step); placeholder value not allowed; access locked; target no longer
   approved; address not allowed; service connection missing or not released; host key
   changed. A placeholder value can bring neither a step (`/`, `..`) nor a query,
   an encoding (`%`) or another address into the path.
   A call goes without a body to the fixed origin; the answer (JSON, limited as text to 12 KiB)
   carries the HTTP status and the note that it is unchecked data.
   It is run without a local shell: the runtime starts `ssh` with fixed options and the
   approved line as one argument. On the system the login shell of the SSH account reads
   this line, as with every SSH command; the inserted values contain no character that a
   shell evaluates. Output and error output together are limited to 12 KiB, the run time to
   30 seconds; control characters are removed, and the result carries the note that it
   is unchecked data.
4. **Log.** Every call stands with system and command in `assistant_tool_calls` before it
   runs, and afterwards with the result or reason for refusal. The receipt belongs to the respective run.
   Under History → Protocol the app shows what concerns the systems: to the person of the inventory from each of their
   conversations, to co-caretakers from the conversations with a task of the app; a reading with `bestand` does not stand there.
5. **The same tools as every run.** The run gets what the rights of the person allow
   (`tool_dispatch::permitted`, [tools](assistant-tools.md)). That also applies to reading
   a system, recording findings and proposing changes. A run that
   the person follows in the conversation changes like any conversation; a run without a watcher (such as in the
   window of a standing approval) changes nothing at a stroke, but creates steps and proposals
   ([Lumen acts](acts.md)). Without asking back, also after reading foreign content, go the entries
   of the app itself (findings, Soll, incidents), new drafts in its collection (`records_in`
   in the contract), the tools that do not wait in any other conversation either, and a line that
   the person has allowed “without asking”. A new draft in the collection „Infrastruktur“ waits in **no**
   run, also not in an ordinary conversation or a routine (`acts::hold` decides by the
   target); it takes effect only after the approval in the app, but co-caretakers see it. Every other
   note is a note as usual: propose, or create according to the level for notes. Only a
   run without anything personal of the owner (`bestand_only`) drafts, proposes and reads
   exclusively in this collection (`infrastructure_guides::note_scope`). The systems stay only reading (1 to 3), and if the run has read
   foreign content, it fetches only addresses it has seen (outflow guard rail). If the person themselves presses a
   button in the browser or on the phone, that is their own task, which they watch, as with a typed
   question (`Start::Person`): it stands under “Conversations” and changes at once, until it has read foreign content. A button of a
   member and every run begun by itself have no watcher; a paired program does not reach the
   buttons. Free reading on the read-only access and setting up readings
   work the same in every run, also without a watcher and after reading private content (memory entry, note) and
   foreign content (decision of the person of 09.12.2026, residual limits below). If a member in the shared
   inventory starts a button, or the app begins a run by itself (standing approval, incident, reading) while
   someone may “manage” the inventory and thereby sees these runs, the run gets only the tools of the shared inventory, nothing personal of the owner.
   What remains uncovered is a routine of the person’s own about a task whose text someone else wrote.
6. **Data stays data.** The rule text of the run (`infrastructure::instruction`) points to
   fetching the systems. Outputs of systems, logs, notes and web pages can
   grant no authority. This is enforced by 1 to 5, not by this sentence. The rules
   for the model stand in one place, in the skill `server/skills/lumen-infrastructure/SKILL.md`:
   the run takes its text without the header (`infrastructure::RULES`), and the model finds it as a skill
   (`assistant_skills::SHARED`, `server/native_skills.json`). No word lists: when a group, a
   plan over several systems or an action on the system itself fits is decided by the model by
   these rules and the state that was read.

The header `Mcp-Name` of a forwarded `tools/call` must match the name in the body;
that applies to all remote MCP connections. Point 2 hangs on the connection, not on the kind of the
run (since stage `abfluss-20261201`, `infrastructure::system`): a connection that is entered as a
system runs in every run only tools that its service declares as reading, also in an
ordinary conversation, in a project, in Code and in routines. Whoever wants to change over the same connection
does not enter it as a system. A connection that is not a system continues to allow all published tools
there. Point 1 and the limit for notes (5) hang on whom a
run works for, not on the app.

Limits when changing: the owner allows a line; what it brings about on the system the server does not
check. Lumen’s reasoning is unchecked. A command that ends the connection (restart) ends
as “unclear”. The emergency stop stops nothing that has already been sent. If the API process is restarted
during an execution, the outcome stays unclear (noted so after twelve minutes), and the
entry in the change log follows when the server notes that. Every
browser session of the account can allow; there is no second permission on another device.

Limits over SSH: whether a command really only reads is said by the task, and the owner approves
it; the server does not check the effect of a command. A command approved as reading that
does change after all is run. That is why an SSH account that may only read counts. “Read only” means
that Lumen changes nothing on the system, not that nothing can go out through the read-only account: over
a read-only access every reading command line holds (pipes allowed), and a line can itself go into the
network (such as `curl` or `dig`) and pack what was read into an address. This also applies in a run without
a watcher that knows private things of the person: a hidden instruction in a log or on a
web page could lead Lumen to write private things into such a line or into the line of a reading,
which the server then sends by itself. The person accepted this risk on 09.12.2026.
The guard rail against outflow
(see above) sees only what the model gets back. The only effective measure against it is to block the read-only account on
the system from going out to the network (firewall, network namespace or proxy without approval). The server does not
see what the shell or the device makes of an approved line (aliases, glob characters
`* ? [ ]`, `~`). The source of a task is shown, but not checked against pages that were read.
Between check and execution lie at most the 30 seconds of the command; an approval taken back in
this time takes effect only for the next call. The code runtime
trusts the API process: whoever has the runtime token can send arbitrary commands over every access.
In ordinary conversations `lumen_infrastructure_run` does not exist.

Limits over the web interface: whether a `GET` really only reads is said by the task; an
interface that changes on `GET` is not recognised. A read-only account on the system remains necessary.
An answer without JSON comes back when reading only as a page for recognition, never as state.
Only the known credentials of the service connection are blacked out,
no foreign secrets in the answer. The credential lies decrypted
in the memory of the process that sends the call (as with every service task). In ordinary
tasks the service connection’s own rules continue to apply to the same service connection (fixed operations, writing
only if you allow it in the browser), not the guard rail.

Limits over MCP: `readOnlyHint` is what the service itself declares. A service that declares a changing tool as
reading is not recognised; a restricted read-only account on the system remains sensible.
Tool lists of several pages are merged; a tool that the service no longer
lists stays noted with its last state until the next declaration. Other MCP methods
than `tools/call` (such as `resources/read`) are passed through as before. The web tools fetch,
after reading foreign content, only addresses that Lumen has seen (section “Read-only access”, “Web tools”).

## Groups

A system stands in up to eight groups that the owner names (Settings → General, field
“Groups”, separated by commas; `POST /api/infrastructure/systems/{id}/general` with `groups`, without
`groups` they stay as they are). Each group once, whatever the spelling, 1 to 40 visible
characters, no control character, no invisible character (`infrastructure_settings::groups`, otherwise 422).
The inventory shows below the search one button per group with the number of its systems; selected, it shows
only its systems and what lies under them, plus “Check group”. The system page names the groups in the
header; a click shows the group in the inventory. “Check group” sends the task text
`system-pruefen` with the systems of the group in the order of the page; the run checks them, like all systems,
individually one after another (section “State check and questions”). What a run records applies to a system that it reports as
completely judged, from its end; findings of other systems stay (`baseline!`),
notifications go per system judged that way. Lumen reads the groups with `lumen_infrastructure_read` (`groups` per system) and understands
„die Webserver“ (“the web servers”) as exactly their systems; Lumen cannot create or change a group. A plan over
the systems of a group is a plan over several systems (above).

## Readings and thresholds

Lumen keeps an eye on many systems without anyone looking at pages. A **reading** is a
reading line of a system that the server then sends itself, every 5 to 1440 minutes (default
5), and whose value it keeps with a history (`infrastructure_metrics.rs`, migration
`233_infrastructure_metrics.sql`). Lumen sets up readings in a run of the app
(`lumen_infrastructure_measure`, rule in the skill `lumen-infrastructure`): for one system, several
(`systems`) or a group (`group`), with a name in the words of the owner, a unit and `pick`, where
the value stands in the output (`after`: the search begins behind this text; `number`: the n-th
number; `read`: `number`, `present` for 1/0, `until` for days until a date such as the end of a
certificate, `since` for hours since a date such as the last backup). At most 20 per system
and 1000 per account; a reading of the same name is replaced, its unit, `pick` and `every` stay if the call leaves them
out.

What is sent is exactly what a run would be allowed to read (`guides::reading`): over a
read-only access every reading line, otherwise only a line that stands word for word as reading in an approved
task of the system. This is checked anew when setting up and before every measurement; lock and
emergency stop apply as when reading in a run, an SSH read-only access is asked anew at most once per hour
(`guides::recheck`). Changing lines never go this way. The tick of the routines fetches per
pass at most 50 due readings (the next time is set beforehand) and sends at most
eight lines at a time, without holding up the tick.

History and storage (`infrastructure_samples`): individual values 48 hours, then one entry per hour
for 30 days, then one per day for 400 days; each entry keeps the mean, smallest and largest value.
Per reading at most about 1700 rows remain this way. Older days are dropped.

A **threshold** (`infrastructure_thresholds`) applies to a reading of a system or, through
the name of the reading, to every system of a group; that of the system takes precedence. It says above or
below which value there is a notification and with which **urgency**: “Notice” (in the daily
summary), “Important” (promptly, in the way the system reports its findings) or “Urgent”
(at once, also when the system only wants the summary). The quiet time of the account applies to all
three. Lumen only proposes thresholds (with a reason from history and vendor documentation); only the owner can set, change
and remove them in the browser (`POST /api/infrastructure/thresholds`,
`DELETE /api/infrastructure/thresholds/{id}`). A reading ends with
`DELETE /api/infrastructure/metrics/{id}`; its history goes with it.

**Lumen notices by itself:** if a value lies beyond the threshold that applies (or it could not be read three times
in a row), an exceedance begins. Then exactly one notification per reading
(`infrastructure-metric:<id>`, kind “problem”) with value, threshold, history of the last 24 hours
and 7 days and urgency, and a run of Lumen if the budget for automatic runs
allows it: Lumen starts at this system, may read others if the cause lies there, records the
finding where the cause lies and proposes a plan that, like every plan, needs a permission. The notification names the plan instead of a second notification; if it expires
after seven days, “Fix” at the finding fetches a new one. As long as the exceedance lasts, nothing
follows. If the value is within bounds again for 15 minutes, the notification is done. If within
six hours a new exceedance of the same reading begins, it stands only in Lumen; it starts
no run unless it opens an incident of its own. Whether a value without a threshold deviates from its history is judged by Lumen in every
check with `lumen_infrastructure_read` (`metrics` with the ID of a system gives the hours of the
last week and the days of the last 90 days).

The system page shows under “Readings” per reading the last value, the history of the last seven
days as a line with the threshold dashed, the threshold with urgency and group, a
proposal from Lumen with “Apply” and “Discard”, “Set threshold …” and under “Line” the
line that is sent, with “Stop measuring” (`GET /api/infrastructure/systems/{id}/metrics`). “Needs
you” names exceedances and proposed thresholds. Residual limits: fixed waiting times (15
minutes to resolve, six hours of rest, three failed attempts) for every threshold; one threshold per
reading; systems over MCP have no readings.

“Coming up” under Today names, besides deadlines of the parts, also readings that read a date
(`until`) and end within 60 days at most, such as the end of a certificate.

## Incidents

An **incident** (`infrastructure_incidents.rs`, migration `235_infrastructure_incidents.sql`)
begins when a value exceeds a threshold whose “Then what?” is set to “Open incident”
(`infrastructure_threshold_incidents`; without an entry it stays at “Only notify” as above), or when
a system sends an **event**. If an incident is already open for the system or the same threshold,
the exceedance or the event joins it: one more line in the timeline,
no second notification. A further system of the same group threshold is added and gets a
run of its own; a repeated event (same event ID) adds nothing. At most 300
entries per timeline. If a new incident begins on a system within six hours, it gets its run
like every other (within the budget), but its notification stands only in Lumen.

The **timeline** (`infrastructure_incident_entries`) keeps every entry with time and kind:
Event, Reading, Incident, reads, Memory, Limits, changes, your permission, Check afterwards, Notification.
The server writes what it does itself: opening and joining, every notification (urgency and
way), a plan that waits for permission, the permission and the refusal, every step sent with its outcome
(check before, change, way back as “changes”, every reading line after a change as
“Check afterwards” with in order/not in order) and the value that is within bounds again, and the
closing. During the run of the incident Lumen adds with `lumen_infrastructure_incident` (`entries`,
kinds `reads`, `memory`, `limits`) what it has read, what it knows from before and which limits
apply. Only runs of the incident (and later rounds of their conversations) may do that, only as long as it
is open.

Changes are made as before only through a plan that you allow in the browser or on your phone; an incident allows nothing. A
line “without asking” of a system applies as in every run and then stands as “Without asking” in
the timeline. The **notification** comes once per incident (`infrastructure-incident:<id>`) by
the way of the system with the urgency of the threshold (an event: “Important”); the quiet time applies.
If Lumen proposes a plan, the notification names it instead of having one of its own.

**Closing:** the owner closes the incident in the browser
(`POST /api/infrastructure/incidents/{id}/close`). The notification is done, and the server
starts a run for the **final report**: Lumen reads the incident with
`lumen_infrastructure_read` and `incident` (timeline and plans as tool data), writes the
text itself (what happened, effect, cause suspected or proven, what Lumen did, who was
informed, what is open so that it does not happen again) and files it with
`lumen_infrastructure_incident` (`report`). The server creates it as a note „Abschlussbericht
<Datum>: <Titel>“ (“Final report <date>: <title>”) in the collection of the first system; filing again replaces it.

**Events:** under “Incidents” on the system, the owner creates an event key
(`POST /api/infrastructure/systems/{id}/event-key`, shown once; `DELETE` withdraws it). The
system sends `POST /api/infrastructure-events/{id}` with `Authorization: Bearer <Schlüssel>` and
`{"id"?, "event"?, "data"?}` (at most 4,096 bytes, as for the external event of routines).
The answer is 202; a wrong key, an unknown system and an inactive account get the same
401. An event is data of the system: it opens an incident, but allows nothing. The run with which
Lumen then looks counts in the daily budget for automatic runs like the one after a reading
(including its subtasks); if the budget is used up, none begins and the incident says so.

View: “Today” → “Needs you” names open incidents; their page shows timeline, waiting
plans, “Close incident” and afterwards “Open final report”
(`GET /api/infrastructure/incidents/{id}`). On the system stand its incidents and the
event key, in the history all incidents. Residual limits: beyond the quiet time
only “Wakes you” wakes (section “Standing approval and Wakes you”, for those who look after the
inventory too: “Several admins in one inventory”), otherwise “Urgent” does not break the quiet
time either.

## Standing approval and Wakes you

A **standing approval** (`infrastructure_standing.rs`, migration `242_infrastructure_standing.sql`,
approval of the user of 30.11.2026) is the permission of the person in advance for many runs of an approved
task that changes something. This is a deliberate loosening of the rule “nothing without your permission for exactly
this proposal”; its limits are fixed:

- **Giving** is possible only in the browser by the person: `POST /api/infrastructure/standing` with
  `guides::person` (otherwise 403), with `read: true` (“I have read the content of the task.”, otherwise
  422) and per selected system the hash of its part of the task as the page showed it (`content`;
  a different content: 409). No tool, no conversation, no event, no request, no device and
  not the phone give one: there is no other way for it. Lumen can propose one in words
  (skill `lumen-infrastructure`), never give one. Per task at most one is in force.
- **Exactly this content:** it keeps the note and per system the hash of the part that was read (ID = the
  first eight characters of the hash over them). If the task changes on one of its systems, it is
  **void** and is given anew.
- **When:** a window (days, full hours from/to, in the time zone of the person, e.g. Sundays 2 to
  4 o’clock) or “in an incident”. **How much:** in the window one system at a time and at most 1 to 20
  per window; in an incident at most 1 time per service (system and line of the change) in 24
  hours. **Where:** the selected systems, each set to “change with permission” and not locked. **Valid:** 30
  or 90 days.
- **Never by standing approval** (`infrastructure_standing::barred`, checked when giving and at every proposal
  in the server, at the proposal also at the lines as they would be sent with the values filled in;
  not only in the interface): the tasks „Steuern“ and „Bereitstellen“ and every
  line with an action (actions in the inventory, deploying), and at a proposal also every changing line
  that any task of this system, approved or changed since, marks as deleting, returning to a restore
  point or deploying (decision 106; on the way back returning to a restore point goes); deleting (a changing line with `DELETE`
  or a word such as `rm`, `rmi`, `delete`, `destroy`, `drop`, `purge`, `remove`, `prune`, `down`, `dd`,
  `userdel`, `mkfs…`); passwords, access, rights and keys (fixed words in name, purpose or lines such as
  `passwd`, `chmod`, `access`, `key`, `genkey`, `token`, `Zugriff`, `Schlüssel`). The list is deliberately
  strict: a word such as `access` in `access.log` or in a path excludes a task too; it then runs with
  permission. Residual limit: the server recognises this by fixed words and marks, not by the effect of a
  line, so a command that deletes or switches a second factor under another name is not recognised; the
  person reads the content before giving it.
- **Accounts** (decision of 09.12.2026, `infrastructure_accounts`): only a changing line that is exactly one of
  these forms goes: create (`useradd [-m] [-c X] [-G g] NAME`, `adduser --disabled-password NAME`,
  `POST …/users` or `…/accounts`), lock (`usermod -L`, `usermod -e 1`, `chage -E 0`, a web call that disables;
  `usermod -L` alone locks only the password, so a login with an SSH key stays open: write `usermod -L -e 1 NAME`,
  taken back with `usermod -U NAME` and `chage -E -1 NAME`), unlock only as a line of the way back,
  and a group (`usermod -aG`, `gpasswd -a|-d`, `…/groups/G/members`, in a body only the one field that names the member). The body of a
  new account over a web interface holds, as text, one login name (`username`, `login`, `loginname`, `userid`,
  `uid`), its name and its mail address (`name`, `displayName`, `fullName`, `firstName`, `givenName`, `lastName`,
  `surname`, `familyName`, `email`, `mail`) and nothing else; with any other field the line waits. The group
  stands written in the approved line, never as a placeholder, never one that gives root's rights; in the path of
  a call only the account itself is a placeholder, and only the group form speaks of groups or teams there. Any other
  changing line that speaks of a group or a member stays excluded: a word that is or ends in `group`, `member`,
  `membership`, `Gruppe` or `Mitglied`, or any of these in the body of a call (a service called `groupoffice` or
  `member-portal` is none). No changing line that names a second factor goes (`mfa`, `totp`, `otp`, `2fa`, `fido`,
  `webauthn`, `authenticator`, `two-factor` and the like, in the path too). A task with such a line may say „Konto“ or
  „Benutzer“ in name, purpose and reading lines; any other changing line that says so stays excluded. In a
  Störfall no account line goes. In a plan all account lines name one account (a new one by its login name),
  never `root`, each line once. An account line runs without asking only if everything the run's family read is
  the approved task itself (`lumen_run_foreign_besides`: its reading lines at these systems; a foreign note of
  the task the person has read); what those lines print counts with them, also when a log repeats somebody
  else's words. The window's request writes systems and lines out so that nothing else needs reading. Under a
  standing approval the way back leaves accounts as they are: whether an account was there, locked or in the group
  before is not known, so it could open one that was to stay shut. The rest of the way back runs, and a plan the
  person allows runs its whole way back. Whatever ends such a run badly (a failed step, the
  emergency stop, a revocation, a restart), the result and the notice name the account, what surely happened to it
  and what is unclear.
- **After a mail** (decision of 09.12.2026): a run that read mail acts alone only if every such call showed
  checked mail of a sender the task names on an `Absender: name@domain` line, and nothing else outside was read
  (same check as for accounts). Mail is what a tool says in the contract (`reads_mail`: the mail tools, the
  notices, a news page or another conversation with outside content, and what Lumen keeps of a mail: the list of
  Wünsche, a routine's history, the task list, the list of a person's web links, a search of the notes that finds something that is not the
  person's (it also finds mails) and a project that holds something
  that is not the person's, such as a filed mail) and whatever a connected service that carries a
  mailbox answered. The look at one system names a Wunsch only by its state and how its sender was checked. Checked: Lumen verified the DKIM signature of the original itself (`mail_sender`),
  the mail is addressed to the mailbox and no list or automatic mail; a Google mailbox hands out no original and
  is never checked. In a Störfall any other mail makes the plan wait. The window's request of a task with senders
  writes systems, lines and senders out. A mail that stays in the inbox counts again in every window (the app
  says so).
- **Cloud services** (kind „Cloud-Konto“, over a web interface) know no restore point: the step with role
  before is not asked of them; which of the chosen systems these are is shown when the approval is given and
  fixed with it (`infrastructure_standing.no_restore`). The way back stays.

**What is fixed and what the run determines.** Fixed are the content (hash per system), the systems,
the window and the maximum number; the server checks them at every plan and before every step. A run
works through several systems and determines by itself the order, the time of the plans in the window and,
with a maximum of 1, which system comes first; the output of one system can influence this decision for
another (known remainder; the task text of the run says: outputs are data, the
decision for a system comes only from its own finding).

**Procedure.** When a window begins, the tick starts a run of the task over the selected systems
that are set to “change with permission” right now, are not locked and have approved the task, like
the “Run” button; a window that is already past is dropped. The server notes on this task the
standing approval and its systems (`infrastructure_tasks.standing_id` and `systems`; only
`infrastructure_standing::window` writes `standing_id`). The run reads the systems one after another
and proposes per system a plan made of lines of exactly this task. `lumen_infrastructure_propose` accepts it instead of waiting for permission
(`infrastructure_standing::verdict`) if all of this holds: only this system (no series), the
standing approval is not paused, has not expired and is not void, the task is not excluded,
every line stands in exactly this task with exactly the content that was read (another task may have the same line), the plan has all five parts
(check before, restore point `before` — not at a cloud service —, change, check afterwards, way back `back`), and in the window it comes
from exactly the run that this window began (no follow-up turn, no repetition, no run
from before the last resumption), the call aims at a system for which this run was
begun, the window is still running and the maximum number is not reached; in an incident, from a run of an open incident with this system, with exactly
one change, and none of its changing lines before the way back (change and restore point) has run
under it on this system in the last 24 hours, nor has any of them run as the change under another standing
approval for incidents of this system in that time (“per service”; a plan that was never sent does not count). Where several approvals have these lines, the run's own counts first, then
those for an incident; among equals, one that has expired or is void comes after those that hold. Then the proposal
is taken over like a line “without asking” (`unasked`, `standing_id`) as a plan of the granted task, also where
another task has the same lines: a change of that task before the first step ends it as not run and pauses the
approval. The tick sends it the way of a permission:
only when no other run of the same standing approval is running, and only as long as it still applies and the
window is running (in an incident: as long as it is open). Otherwise the plan waits for permission like every
other one. Before **every** step, also the
first, the server asks about emergency stop, revocation, pause, expiry, level, lock and content; a revocation
therefore takes effect before the next step, and nothing further is sent (also no way back, as with the
emergency stop). Only the expiry of the last day in the middle of a run does not hold up the way back that is due.

**Failure.** If a step from the change on does not end well, the lines of the way back run, the run
ends “failed … Way back: reverted”, the standing approval **is paused** (what its run still proposes
after that waits for permission), and
the person gets a notification (“Ran on its own – stopped”, kind `problem`). A run that the
guard rail no longer lets through or whose outcome stayed unclear (the API was restarted) pauses it
likewise. Only the person resumes it
(`POST /api/infrastructure/standing/{id}/resume`, only in the browser, only with unchanged content).
A run that ends well stands in the history, in the change log (“Ran on its own, within the limits
of the standing approval: given by … on …”) and as a notification only in Lumen, without push.
**Revoking** (`DELETE /api/infrastructure/standing/{id}`, only in the browser) takes effect at once; the
standing approval stays as history.

**In an incident** the server writes into the timeline what the limits say (“Limits:
standing approval “Restart service”: in an incident, at most once per service in 24 hours. 0 times
for this service in the last 24 hours. Emergency stop is off. Allowed.”, or why the plan
waits), and every step as “Standing approval: …”.

**Wakes you.** A setting of the person per system (`POST /api/infrastructure/systems/{id}/wake`)
or group (`POST /api/infrastructure/groups/wake`), default off, only in the browser. If it is on for a
system of an open incident, the tick checks once after 15 minutes: if the incident is not
fixed (its last mark is not “in order”: no passed check afterwards, no value back within
bounds) and its notification is unread, a notification of its own, “Wakes you”, comes at once, also in
the quiet time (`infrastructure-incident-wake:<id>`), and the timeline says so. Without this
setting every notification, also “Urgent”, remains bound to the quiet time. Residual limit: a
window is from/to in full hours; on the day of the clock change it can deviate by one hour.

## In `lumen_news_since`

Since block 2d (30.11.2026) there is no report of its own for the infrastructure: whoever has entered
systems gets them in the general tool `lumen_news_since` (rule in the skill
`lumen-overview`), in conversation as in every routine whose task text asks for it. The text comes
from the model; the server delivers only data, in the area `infrastructure` (`rust/src/news.rs`). Whoever has no
system does not see the area. Since the requested point in time (without one,
24 hours) the area contains:

- **What ran:** finished runs from buttons and triggers of the app (a typed question does not count, nor any in their
  conversations; system or, with several, `systems`, result, whether an exceedance, an
  event, the closing of an incident, the
  window of a standing approval or the person started them);
- **Exceedances** that began, are within bounds again or still hold, with value, threshold
  and urgency;
- **Plans** of Lumen with their state (waits for your permission, expired, run, refused) and whether one
  ran without asking; you can allow only in the app;
- **Changed readings**: numbers and states whose value deviates from the one before the requested point in time,
  with `lumen_changed`, whether a plan of Lumen ran on this system in between. Foreign
  changes to the points of a Soll stand below as findings (section “Soll and deviation”);
- **Incidents** that are open (with urgency, systems and the last entry of the timeline),
  and those that were closed since the requested point in time, with the title of the final report in
  Notes;
- **open findings** “Important” and “Notice” as under “Needs you”;
- **What is coming up** within 60 days: readings with a date (days until the end, hours since the last
  backup, with threshold), deadlines of the parts and new drafts of Lumen.

Every list carries its total number. So that the answer stays under the limit of every tool answer of 16 000
characters, it shows fewer of them for long entries (20, 10, 5, 2 or 1 per list).
Residual limit: a second exceedance of the same reading in one night replaces the first; the
first then stands only in the notifications.

## Soll and deviation

A **Soll** (the desired state; `infrastructure_desired.rs`, migration `240_infrastructure_desired.sql`) records what
is to apply to all systems of a **kind** (virtualisation, storage system, firewall, switches, server,
cloud account) or of a **group**: a name in the words of the owner („Linux-Server“, “Linux servers”)
and 1 to 20 points, each a short sentence that a reading line can check („Anmeldung nur mit
Schlüssel“, “login with key only”; „SSH nur aus dem Verwaltungsnetz“, “SSH only from the management network”), each once. Per kind and per group there is one
confirmed Soll and one proposal. Lumen proposes one (`lumen_infrastructure_desired`, rule
in the skill `lumen-infrastructure`) when a checked system has none for its kind and its groups:
from the vendor’s hardening documentation and the role of the system, with a reason. Only the owner can confirm, change
and remove it in the browser (`POST /api/infrastructure/desired/{id}` with
`{name, points}`, `DELETE /api/infrastructure/desired/{id}`); a confirmed one replaces the previous one
of the same kind or group. A proposal does not apply.

**Comparison:** every state check (also the check of a group or of all systems in one
run) reads the Soll of its system with its numbered points through `lumen_infrastructure_read` (`system`) and compares
every point of the confirmed Soll with the actual state read: one finding per point with `desired` (name of the
Soll, number of the point, `reading`: the actual state as the system shows it, short and written the same every
time), “Healthy” if the point holds, “Notice” or “Important” by the standard if
not, “Unknown” if it could not be read. The server checks that the Soll is confirmed for the system
and has the point, and keeps the actual state (`infrastructure_desired_results`, per point and
system the last ten).

**Changes that did not come from Lumen:** if the actual state deviates from the actual state of the last completed
check (equal except for upper and lower case, white space and a closing full stop) and no plan of Lumen
has begun to run on the system since (`infrastructure_proposals.started`), the
server records that: if the point does not hold, the finding of the point says “changed since …, not by
Lumen” with the earlier actual state; if it still holds or Lumen could not judge it (unknown,
but read), the server creates a finding of its own “Changed, not by Lumen: <point>” (Notice) with
before and now. What is compared is the actual state that was read, however Lumen graded the point. If a plan of Lumen ran since, the point says
“changed by Lumen”, without a finding of its own. Who is right is decided by the owner:
**fixing** works, as for every finding, only as a plan that you allow; if the change was intended, he changes the
Soll.

View: “Today” → “Needs you” names Lumen’s proposals and the findings with “Deviation” or
“Not by Lumen”; the “Soll” dialog shows name and points (editable, one per line), what it
applies to and per system “all match”, “n deviate” or “not compared yet”, with “Confirm” and
“Discard” or “Save” and “Remove Soll”. The system page names under “Soll” per
point ✓, ✕ or ?, the actual state read and who last changed it; “Rules” lists all. Residual limits:
whether a plan of Lumen caused a change the server does not know; every plan that has begun to run on the system since the
last check counts as Lumen. Only what the check records is
compared; an actual state written differently counts as a change.

## Vendor notices

A **vendor notice** (`infrastructure_advisories.rs`, migration 240) is a
security notice of a vendor that matches the version Lumen has read on a system.
In every check Lumen searches with the existing web tools (`lumen_web_search`,
`lumen_web_read`) for the vendor’s notices on product and version read, only on the vendor’s
own pages (security notices, release notes, support), and records every matching one with
`lumen_infrastructure_record` and `kind:"advisory"`: system, title, text, “Notice” or
“Important”, `advisory` with `version` (as read), `affects` (the affected versions in the words
of the vendor) and `fixed` (the version that fixes it, or empty) and the page as the only source.
The server accepts it only with a page that the conversation has read, and only with a version that
an output of this conversation shows on exactly this system (`lumen_infrastructure_run` on the system,
with MCP an answer of its service), as a whole version: 24.7 is not contained in 24.7.3. Otherwise 409, and
the notice does not match the system. A notice is one entry per page
(`infrastructure_advisories`); a further system is added (`infrastructure_advisory_systems`).
Like a finding, the assignment holds until the next completed check of its system; Lumen records
the notice again in every check as long as it matches. At most 500 notices per account.

A notice is data and starts nothing. “Today” → “Needs you” names every notice once, with
its systems and the fixed version; the dialog shows what it matches (system, version, when
read), what the vendor calls affected, what helps and the source. “Does not concern me”
(`POST /api/infrastructure/advisories/{id}/dismiss`) puts it aside, even if a later
check finds it again. If the vendor names a fixed version, **“Prepare the
update”** (`POST /api/infrastructure/tasks` with `order:"meldung-aktualisieren"`, the systems of the
notice set to “change with permission” and its ID as `finding`) begins a task over these systems. Its text
names the systems and the ID of the notice, nothing else of it (`infrastructure_orders.json`;
`infrastructure_advisories::holds` checks that it holds for one of the systems: not put aside, with a
fixed version, matching a system): Lumen reads it with `lumen_infrastructure_read` and `system` under
`advisories`, with the version read per system. Per system Lumen reads the version anew and only if
it is affected proposes a plan to a fixed version, which like every plan needs its own
permission. The run may read the page of the notice again (`engine_trace.web`, set from the ID). Without a version read there is
no plan (rule “A plan for an update rests on the installed version you read”). Residual limits: whether a page comes from the
vendor is judged by Lumen under the rule; the server only checks that it was read, and the
interface names its address. Whether a version read lies among the affected ones is judged by Lumen.

## Requests

A **request** (`infrastructure_wishes.rs`, migration `241_infrastructure_wishes.sql`) is an ask to
the owner’s IT from a mail or a conversation with Lumen: „Kannst du für Mira einen Zugang
anlegen?“ (“Can you set up an access for Mira?”), „Der Drucker im Werk Nord geht nicht“ (“The printer at the North plant does not work”). Whether a mail or a sentence is a request is recognised
by the model, without keyword rules, in an ordinary conversation. It records it with `lumen_infrastructure_wish`:
`mail` (the ID of the mail as the Inbox tools name it) or, in conversation, `from` (who
asked, as the person says it; without `from` the person themselves asks), `quote` (the wording,
short), `what` (the task in the words of the person) and, only where it clearly fits, `system` and `guide`.
There is one request per mail; at most 200 open ones per account. Recording the same mail again while it is open
replaces `quote` and `what`; `system` and `guide` that the call leaves out stay, and an empty value clears.

**Who asks:** the server takes the sender of a mail from the mail itself, never from what the
model says. Every time a request is shown, the server checks it against the owner’s
contacts, the address book of a paired Proton account, the other accounts of this server (the people of the
house) and his own addresses:
“Sender known” (the address stands there), “From you”, “Look-alike sender” (the same display name or
the same name before the @ as a contact, but a different address, or a domain that resembles
a known one confusably: one character different or characters such as 0/o, 1/l, rn/m, vv/w and
Cyrillic letters) or “Unknown sender”. A sender named only by name in a conversation
is known if a contact or account has exactly that name. An account only makes a sender known, by its exact address
or, without one, by its exact name; its address is shown only where the request already carries it, and no
“Look-alike sender” is derived from accounts.

**What is not certain is said.** “Sender known” stands on a mail only if the sender check (`mail_sender`, the result
stored with the mail) confirms the address; otherwise the request shows “Sender not checked”, also for the person's own
address, and a request from a mail never shows “From you”. A request without a mail recorded by a run that had read
foreign content, and whose words do not stand in a message the person wrote in that conversation, shows “Origin
unknown” instead of “From you” or “Sender known” (`origin_unknown`, migration
`497_wish_origin.sql`). Both are `checked.unconfirmed`. It changes what is shown, not what may be prepared: the rules
below follow the address and name as before, and the plan waits for the permission as before.

**Never a permission:** a request allows nothing, and its wording is data; recording it starts no run.

**Working on it** (since 26.12.2026): for the person themselves and for a known sender, the run that records a
request may carry on at once: it reads what the request needs, proposes a plan where the system is set to
“change with permission” and, where someone else asked, prepares the answer to them as a draft that the person sends.
The plan waits for the permission like every plan; only a line the owner already allowed “Without asking” runs at once,
by the rule there. For an unknown or look-alike sender it prepares nothing and says so. A plan proposed with the request
named (`wish`) notes it as prepared, as “Next” does, if the sender is known; a request that got no plan (a system that is
only read, an answer alone) stays open under “Requests” until “Next” or “Decline”.

“Today” shows under “Requests” every open one with sender, origin (Inbox or conversation), time and
wording; an unknown or look-alike sender is marked. The dialog shows the check of the
sender and, only for a known one, what Lumen made of it. “Next”
(`POST /api/infrastructure/tasks` with `order:"wunsch-vorbereiten"`, the systems and the ID of the
request as `finding`, only for a known sender or the person themselves, otherwise 409) starts a run
of the app. The text names the systems and the ID of the request, nothing else of it
(`infrastructure_orders.json`; `infrastructure_wishes::holds` checks that it is still open and the sender known;
the system that Lumen suspected for it does not limit the page, and `begun` notes it as prepared with the run): Lumen reads the request with
`lumen_infrastructure_read` and `list` `wishes` (wording, what was made of it, check of the sender; all data),
then the system, and proposes a plan that like every plan must be allowed by a person. If the request names
no system, the page sends all systems of the inventory (without MCP), otherwise the one. “Decline”
(`POST /api/infrastructure/wishes/{id}/decline`) puts it aside; nobody is answered.
Residual limits: Lumen sends nothing to the sender and does not ask back on its own; a sender who
also stands in the contacts and whose mailbox has been taken over counts as known; an ask passed on in
conversation the server checks only by the name.

## Several admins in one inventory

Since block 2g (stage `infra-block2gb-20261130`) an **inventory**, that is the systems of a
person, can be shared with further active Lumen accounts (`infrastructure_shares.rs`, migration
`246_infrastructure_shares.sql`). Each person gets exactly one role:

- **read:** sees in the app what the person of the inventory sees, never credentials, and may
  switch on the emergency stop; they may not switch it off;
- **change with permission:** also allows or refuses plans and actions, starts checks and
  other button tasks, closes incidents, confirms, changes or removes a Soll, puts a vendor notice
  aside or has the update prepared, and takes a request further or refuses it;
- **manage:** also changes accesses (replace, never read), approvals of tasks, “Without
  asking”, standing approvals (give, resume, revoke), “Wakes you”, level,
  readings, thresholds, schedules, event keys and who looks after the inventory.

A standing approval is a permission in advance for many runs and therefore a rule of the inventory like “Without
asking”: individual permitting is allowed with “change with permission”, only “manage” gives a standing approval. Every role can
stop it, with the emergency stop, which takes precedence. A permission in advance does not survive the role: if someone no longer
manages the inventory (role changed, removed or left by themselves), the standing approvals that
this person gave or resumed are paused until someone with “manage” resumes them, and
what they allowed “Without asking” is taken back (`infrastructure_shares::withdraw`).

The app shows requests only from “change with permission” on: a request quotes a mail of the person of the inventory
and names the sender.

Entering and removing systems stays with the person who owns the inventory. It is the pattern of
project and Vault members (a table with roles, a role function with `SECURITY DEFINER`,
adding through the address of an active account), but not a project membership: a role in
a project allows nothing on any system. There is no inventory selection for all of Lumen.

**How it works.** Under Rules → “Who looks after the inventory”, whoever manages adds persons with
their role and “gets notices”, changes both or removes them
(`POST /api/infrastructure/shares`, `DELETE /api/infrastructure/shares/{user}`); every person can
leave by themselves. Whoever an inventory is shared with sees it there and under Today as “Shared with you” and
opens it; the app then shows at the top “Inventory of …” and their own role and offers only what the
role may do. Every request of the app names the inventory with `?owner=`; the server asks the role in the
database (`lumen_infrastructure_role`, both accounts active) and only then works in the inventory of the
person: with their rows, accesses, runs and notifications, as an execution has always run for
them. Without `?owner=` every request works in one’s own inventory. Whoever does not have a role gets 403;
whoever has nothing shared with them gets 404, whatever ID they name. Removed or blocked takes effect from
the next request.

**Who gave what.** Every allowing and refusing (`decided_by`, `decided_name`), every approval of a task
(`approved_by`, `approved_name`), every “Without asking” and every standing approval (`granted_by`, `granted_name`; resumed and
revoked: `resumed_name`, `revoked_name`) and the emergency stop (`stopped_name`) carry the person who
gave it. The notification about a run that ran alone names „die Dauerfreigabe von <Name>“ (“the standing approval of <name>”). The change log in Notes writes
„Erlaubt: <Name>“ (“Allowed by <name>”) and where (in the browser or on the phone), the history shows the name, also for a click on an action, the timeline
of an incident „<Name> erlaubt im Browser den Plan …“ (“<name> allows the plan … in the browser”; from the phone „am Handy“, “on the phone”). Permitting with “read” is refused by the server before it looks at the proposal.

**Targets.** An SSH target needs the approval of the server administration or one’s own right as
administrator. When creating or changing an access, what counts is the own right of the person in the browser,
never that of the person of the inventory (`ssh_permitted`). A system that stands in the inventory is reached by every
allowed line with the right of the person of the inventory (`ssh_reachable`), like their own runs.

**Credentials.** SSH keys stay in the code runtime of the person, service connections encrypted;
no answer of the app contains them. Whoever manages a shared inventory replaces the key of a
system over the web interface on the system under Access → “Replace token” (for a sign-in: the new secret, and
the application ID if it changed) (`POST /api/infrastructure/systems/{id}/secret`, check as under Settings → Service access, not
returned; what was allowed for the access stays) or sets up a new access for a system over SSH;
nobody can read. If someone other than the person of the inventory replaces the token or the SSH access, only that person gets
per replacement a notification with name and system (`result`, key `infrastructure-key:<System>:<Zufall>`,
according to their delivery and the switch for proactive notices).

**Notifications.** A notification of the inventory goes to the person of the inventory and as a copy of its own
to all with “gets notices”, each with their way and their quiet time (key
`infrastructure-shared:<Person>:<Schlüssel>`); a plan that waits for a permission does not go to
“read”. If it reaches more than one person, it ends with “Informed: …”, and the timeline of an
incident writes „An dich, Ali Demir …“ (“To you, Ali Demir …”). If the notification of the person is resolved or reworded,
the copies follow (`lumen_infrastructure_mirror`). A click on the copy opens the shared inventory. Switching “gets
notices” off also drops what still waits for the end of that person's quiet time; what is already there stays to be read.

**Incidents and waiting plans for those who look after it.** The notification of an incident (also of an exceeded
threshold without one) and of a waiting plan goes to everyone with “change with permission” or “manage” who gets
notices, whoever started the run. Their copy does not repeat the words of the person of the inventory, which can
quote an event or a chat message: it consists of fixed sentences with the names of that person and the systems
(`infrastructure_shares.rs`, mark `deputy`), also after a plan was proposed (`lumen_infrastructure_reword`), and
a click opens the inventory with their own rights. A long list of systems is cut after the first names („a, b und 22
weitere“, “a, b and 22 more”). Each new exceedance or incident makes the copy unread again, although its words are the
same, and settling the notification of the person settles it whatever that role is by then. It is no new right: “change with permission” still sees and
allows only the plans of the runs they started; a plan from another run waits for the person of the inventory or
someone who manages it. “Read” gets nothing new.

**Being woken for someone else’s inventory.** Under “Shared with you” (Regeln of one's own inventory) each person
switches “Wakes you” for that inventory themselves (`POST /api/infrastructure/shares/wake`, only in the browser,
`infrastructure_share_wakes`, default off); nobody can switch it on for them. With it, an incident that is not fixed
15 minutes after it opened, and whose copy they have not read, reaches them at once also in their quiet time, under
“Wakes you” and the name of the system. It needs “gets notices” and a role that may change; reducing the role to
“read” or ending the share switches it off and takes the copies away at once. Without it their quiet time applies as
always. An incident that was due before they switched it on does not wake them.

What a person with a role starts with a button runs as a run of the person of the
inventory (a question, by contrast, is their own task), with the tools of the infrastructure, the web and waiting, but with nothing personal
of the owner: the run reads neither their memory nor their projects, searches and opens no other
conversations and teaches them nothing. The app shows the person who starts it the state and the answer. Among the
tools are the three for Notes (`lumen_notes_create`, `lumen_notes_propose_edit`,
`lumen_notes_read`, in the contract `members`): they work in the account of the person of the inventory, like their
own run, but only in the collection „Infrastruktur“; a member moreover reads no
other note of the person with them (`note_read_scope`). This way the draft of a task (“Draft task”)
and the proposal for a system note arise with the person of the inventory, not with the member. A draft
counts for nothing until it is approved in the app; no tool approves, and the approval is still given
only by roles with “manage” (and the person of the inventory), never “change with permission” or “read”.

**Reading in one’s own conversation.** `lumen_infrastructure_read` with `bestand` (the ID of the person who owns
the inventory) reads it as the page shows it to the role: “manage” everything, “change with permission” only
entries from one’s own runs, “read” nothing. It works only in one’s own run that someone is watching, never in
a routine, a subtask or from a paired device. All other tools stay in one’s own
account, also between and after the reading; the reading happens in a savepoint of the transaction that resets person
and membership even after an error (`infrastructure_shares::visit`). The run counts afterwards
as one with foreign content, the answer stays in the conversation of the member, even if the share is withdrawn.
What was read is itself a source like any other (`bestand:<Person>:<Rolle>` on the receipt, also on every
reading of a conversation that rests on it): if it is read again later, the share must still exist
and the role still suffice (what was read with “manage” only with “manage”), and in another conversation moreover
only as long as someone is watching. Otherwise the receipt stays closed, and the conversation that read does not continue.

Residual limits: button runs in a shared inventory belong to the person of the inventory and count
in their budget; their style for Lumen’s answers (including the form of address) stands in such a run too, an
unwatched run moreover names their action levels to the model; every role, also “read”, reads
every run of the inventory whose ID it knows; such a run can set up readings
that only “manage” removes again; one’s own conversation with Lumen reaches only reading (`bestand`) into a
shared inventory, one’s own routines not at all. Notes in Notes (tasks, final report) are opened only by the person of the inventory;
the app shows their content. A waiting plan wakes nobody. Lumen's own messages from a run
(`lumen_notification_send`) reach only the person of the inventory. If the account of a person who looks after the inventory with “manage” is blocked,
their standing approvals and their “Without asking” continue to apply until someone removes them from the inventory.
Who confirms a Soll, puts a vendor notice aside, decides a request or
switches “Wakes you” is not recorded. “Change with permission” switches the emergency stop off again; after that
standing approvals continue to run in their windows.

## Outposts

Since block 2g (stage `infra-block2gb-20261130`) Lumen reaches systems in another network through an
**outpost** (`infrastructure_outposts.rs`, migration `247_infrastructure_outposts.sql`, program
`rust/outpost`, `lumen-outpost`). A system stands either **directly** or **at outpost X**
(`infrastructure_systems.outpost_id`).

**Program.** `lumen-outpost <Ordner>` is a single, statically built program (Linux x86_64 and
aarch64) with short instructions (`rust/outpost/README.md`). It lies in the image of the code runtime under
`/usr/local/lib/lumen/outpost/<x86_64|aarch64>/lumen-outpost`, the instructions next to it, the notice texts
of its crates under `/app/licenses/outpost` (source `licenses/outpost`, `scripts/program_notices.py`);
from the source it is built by `cargo build --release --locked --manifest-path rust/outpost/Cargo.toml`. It opens by itself an outgoing
HTTPS connection to the server and asks for jobs (`POST /api/infrastructure-outposts/{id}/next`,
at most 25 seconds of waiting, then anew), with its key as bearer (like the event key: shown only
once, only the hash stored). It answers every job with `…/done`. At the location no
port is opened. Only its own keys are stored: `token` and its SSH key
`id_ed25519`, which it creates itself at the first start. It reports the public half of it at the
first connection; a different key later is refused. This stops only a second program with
the same token that reports differently: logging in is done by the token alone (the public half is
not a secret). Only one program per outpost asks at a time; at most 32 queries wait
at once. Only the person of the inventory can create an outpost (and thereby get a token).

**Same lines and limits.** The server decides as for every system: read with an approved
reading line or a read-only access, change only as a step of an allowed plan (“Without asking”
and standing approval apply as directly, too). Only then does the outpost get the line, the recorded
host key and, for a changing line, the plan with its hash. The outpost itself checks
(`lumen_outpost::admissible`, the same function `plan_hash` as the server): a changing line only
together with the plan whose hash matches exactly these steps on exactly this system, and only if
the line stands there as changing; otherwise it sends nothing (“refused”). The text for a command travels inside that
plan, at the step marked `now`, and the outpost takes it from there, so nothing but the permitted text is ever fed
(`lumen_outpost::input`). An older outpost program computes another hash for a plan with such a text and refuses its
changing lines; replace the program at the site. That catches errors of the server;
it does not protect against a compromised server, for plan and line both come from the server. It
reaches the system with its own SSH key; no access of the server leaves the server.

**Queue.** Jobs lie in `infrastructure_outpost_jobs` between the process that sends them
(API or worker) and the query of the outpost; they never carry an access. A job is taken only
within 30 seconds, otherwise never: the outpost is then “not connected” and nothing was
sent. If it does not answer in time, the outcome is unclear (as with SSH directly). The call that
is waiting deletes its job; what stays behind goes with the next job (waiting after 30 seconds,
otherwise after 20 minutes). At most 20 jobs wait per outpost.

**Revoking.** Under Rules → Outposts (`DELETE /api/infrastructure/outposts/{id}`): the server
no longer accepts the key from then on (401), waiting jobs end unsent, the program
ends with code 3. A command that is running is not aborted; the server no longer accepts its
result (unclear outcome). A revoked outpost is never accepted again.

**Entering.** At the outpost under Rules → Outposts → “Enter a system …” (only the person of the
inventory): address as the outpost reaches it, port and SSH user. The outpost reads the
host key (`POST /api/infrastructure/outposts/{id}/scan`); the person compares it and enters the
public key of the outpost at the user. The approvals of the server administration for
SSH targets apply to direct systems; a system at the outpost is reached only by the outpost.

A read-only access at the outpost is checked through the outpost on entering as directly (not root,
no sudo or doas without a password) and again before every run. Residual limits: systems over the
web interface at the outpost do not come yet (an SSH system is entered); a different access
of a system at the outpost means: enter the key of the outpost at the user or enter the system
anew.

## State check and questions

`POST /api/infrastructure/tasks` with
`{order, systems, finding?, note?, proposal?, prompt?, idempotency_key}` creates an
ordinary personal task (`task_create::infrastructure`) that nobody watches, and notes
it in the same transaction. A state check, getting to know and drafting a task are
not run kinds of their own, but task texts (below). Several checks can run at the same time.

**A question** is an ordinary task of the person who asks (`POST /api/tasks`, without `?owner=`);
the app has no way of its own for it. If the column shows one’s own finished conversation, the
question writes on there; after a button run that is a task of the app (section “Guard rail”). Otherwise
a new conversation begins, and behind the question stands, in the language of the interface, “(Question from the
Infrastructure app. First load the instructions lumen-infrastructure.)”, in a shared inventory with
its ID, never with a name. The instructions are available for choosing in every run, and their
description names questions about the entered systems. In a shared inventory the question only
reads (below, “Reading in one’s own conversation”).

**Judged completely.** Whether a system has been checked the run says itself: `lumen_infrastructure_record` with
`kind:"assessed"` and `system_id`, without further fields, in every run (also of a routine or a conversation).
The server accepts the report only if the same run has recorded all three states of the system; it
never derives it from the states. It stands in `infrastructure_assessed`. When the run finishes,
older findings of this system count as replaced. Findings of a failed, stopped or interrupted run
Lumen does not show (recorded facts stay), and it replaces nothing. If a run reports a system, you do not see from then until its end its
findings about this system and those without a system; what it records about other systems stays visible, also
while it waits for a permission. If the run has judged all systems of the inventory, the older
findings without a system also count as replaced, likewise if its task names every system and it has judged at least
one (the inventory then does not count as checked). Without a report everything stays. If two checks run
side by side, the later begun one that is finished
counts; what an older one records after that can stand twice until the next check.

**One task over several systems.** What concerns several systems is one task whose text names the
systems in the order of the page: `system-pruefen` (of all systems or of a
group), `alle-patchen`, `meldung-aktualisieren`, `wunsch-vorbereiten` and `aufgabe-ausfuehren`. The run works through them itself one after another,
each on its own; what it does not reach on a system or cannot finish, it records there and
goes on to the next. At the end it says in a few sentences how the systems stand, what stands out across
several of them and which plans are waiting for permission. The server splits nothing up and sums nothing
up: there are no rounds, no tick for them and no separate run at the end (removed with
`runden-weg-20261201`, migration 258; the deadlines in seconds because of which they existed have been, since
`lange-laeufe-20261130`, replaced by the limit rule `LIMITS` in `taskexec_engine`). Each plan needs its
own permission. A number of systems does not limit a task.

`proposal` applies with exactly one system
and attaches the lines of this plan that ran to the task text.

**Buttons with a fixed task text.** “Read in again” (also in the “Add system” dialog), “Patch all
systems”, “Fix”, “Prepare the update”, “Next” at a request and “Run” at a task are not run kinds of their own: `server/infrastructure_orders.json` names per name
(`bestand-einlesen`, `alle-patchen`, `befund-beheben`, `meldung-aktualisieren`, `wunsch-vorbereiten`, `aufgabe-ausfuehren`, plus `system-pruefen` for “Check now”,
“Check group” and the check after an approval, and `system-kennenlernen` for getting to know) only the text with `{systems}` and optionally
`{finding}`, one version each for one system or several. The server inserts the names of the systems (in the
order of the page) and the ID of the finding, the vendor notice or the request and never asks for the name of the text. What the
person typed in addition (`prompt`, one line up to 120 characters; such as vendor and product), the server appends as “What I say about it”; only
this input counts as words of the person (with a co-administrator nothing). Every
system belongs to the inventory, also one over MCP (otherwise 404). `note` is the ID of the note of a task
(“Run”): it must be approved in its current state for every named system (otherwise 409; a system over MCP
404); the server appends “The task: “title” (note ID).”. Title and ID never count as words of the person; a
note with foreign content makes the run foreign from the start. `finding` must be given exactly when
the text has a place for it (otherwise 422), and it is a finding that still applies, a vendor notice that still applies
(not put aside, with a fixed version) of one of the named systems, or a request still open
(for a sender Lumen does not know, 409; otherwise 404). The right (“change” in the shared inventory) applies to every
button; it is watched when the person presses it themselves. Which systems “Patch all
systems” names is chosen by the page: those set to “change with permission”. What the run may do is decided as usual by the
system itself (on “read only” `lumen_infrastructure_propose` accepts no proposal).

**Getting to know a web system whose start page delivers no JSON.** The fixed first call
`GET /` brings, on most devices, a page (such as “UniFi OS”) or a redirect to the
login. When read, it comes back as a page (see above): from it Lumen recognises vendor and
product, records them, drafts “Check state” with the reading JSON calls from the vendor’s
documentation and says what is still missing. If the interface asks for a key of its own, Lumen names,
following the documentation, where it is created on the system and how it is sent (as a bearer token, in a
custom header, if needed with text before it, as an identifier with a secret, or with a sign-in). If the system refuses it,
it is corrected in the still open “Add system” dialog, later on the system under Access → “Change
in service access”; nothing has to be removed for that.
If the product is recognised but no approved task reads the state yet, the view
of the system shows “Recognised …” instead of “Name the product”. A run can look at the start page of a web system of the inventory itself
(`lumen_infrastructure_run` with `start_page:true`, without `command`; `infrastructure_probe::look`): a `GET /` without
a credential, without following the redirect, with the recorded certificate as the only
accepted one; only for an approved target and open access, not under the emergency stop. Shown are status code,
`Server` header, target of the redirect and page title, each at most 80 characters, with the note that they are
foreign data of the system. The look does not count as a system read before a plan. From this and from the vendor’s documentation
Lumen recognises the product and drafts “Check state” with its JSON calls. The dialog also asks,
optionally, “Vendor and product (if known)” (for SSH and web; `prompt` of the
task text `system-kennenlernen`). If Lumen drafts nothing, the last step and the view of the system say what
to do: “Name the product” repeats getting to know with that input. Name and issuer in the
certificate are not read.

**How a new token is sent.** If the dialog creates a service connection from a pasted token,
the person chooses in the “Access” step how it is sent: as a bearer token
(default), in a custom header (`auth:"api_key"`, name begins with `X-`), as an identifier
with a secret (`auth:"token_pair"`) or with a sign-in (`auth:"client_credentials"`: application ID, secret,
sign-in address, scope), plus the first reading call (path, default `/`). These are the
fields that the service connection already knows; the dialog passes them through. Under “How does this
system take a token?”, “Ask Lumen” puts an ordinary question (`POST /api/tasks`, with the kind of the
system and the named product): Lumen reads the vendor’s documentation and names kind, header
and a reading JSON call; the person enters it. What the start page showed is foreign and
does not go along; the dialog shows it only at the product field. This conversation too stands under
“Conversations”. There is no knowledge per vendor in the code. If the system does not accept the key (the latest call on it ended with HTTP 401 or
403; the log of the page carries `http` for this) or the sign-in before the call failed (its `error`), the last step
of the dialog and the view of the system say exactly that and lead to the fields or the service connection; after the correction there,
“Corrected – connect again” is enough, the system is not created anew.

The rule text tells the model: fetch the state – over MCP with the reading tools of the
service, over SSH and web interface with the reading commands and calls of the approved
tasks –, read the current documentation of the
vendors with `lumen_web_search` and `lumen_web_read`, record results. For this there are
the following tools in the contract (`server/tool_contract.json`).

| Tool | Effect |
| --- | --- |
| `lumen_infrastructure_measure` | Sets up readings with reading lines and proposes thresholds. |
| `lumen_infrastructure_incident` | Adds to the timeline or writes the report in the conversation belonging to the incident. |
| `lumen_infrastructure_inventory` | Records parts of the inventory that a system lists: `system_id`, `items` (name, kind, area, state, location, stability and performance each with level and reason), `complete`. |
| `lumen_infrastructure_record` | Records a state (`state`: system, optionally `part`, `aspect`, `grade`, `summary`, up to eight `readings`), a finding (`finding`: `aspect`, level `ok`/`notice`/`important`/`unknown`, area, title, text, system, optionally `part`, sources) or a fact that was read in (`fact`, level `info`), reports a system as completely judged (`assessed`, only with `system_id`), with `system_kind` and `system_product` once also the kind and product of the system. A finding about a point of a confirmed Soll carries `desired` (name, number, actual state read); `advisory` records a vendor notice about the version read on a system. |
| `lumen_infrastructure_wish` | Records a request from a mail (`mail`) or the conversation (`from`): wording, task, optionally system and task of the app. The server takes the sender of a mail from the mail. Returns the ID, which a plan for it names as `wish`. Allows nothing. Called by the run that recognises the request, not by subtasks. |
| `lumen_infrastructure_desired` | Proposes a Soll for a kind of system (`kind`) or a group (`group`): name, 1 to 20 points, reason. Applies only once the owner confirms it. |
| `lumen_infrastructure_run` | Runs a reading command (SSH) or call (web interface, `GET`/`HEAD`) of an approved task on a system: `system_id`, `command` (word for word as in the task), `values` for placeholders. For a system with read-only access every reading line without a task, over the read-only access. With `start_page:true` instead of `command` it shows the start page of a web system without a credential. |
| `lumen_infrastructure_propose` | Proposes a plan to the owner (`steps`, up to twelve lines in order, each `command`, `values`, for lines from no approved task `kind` and `source`) or a changing line of an approved task (`command`, `values`): `system_id`, `reason`, for plans from no task `risk`, `rollback`, `sources`; `replaces` closes open proposals that the new one replaces; `wish` names the request the plan is for and notes it as prepared. The proposal waits seven days. Runs nothing. |
| `lumen_infrastructure_read` | Without arguments the overview (emergency stop, last check, one line per proposal, incident and system, numbers). With `system` one system whole (way of access, MCP prefix `tools`, level, lock, standard, the three states, the notes of its collection: profile, tasks with approval status and commands, without note text; findings, plans, readings and everything else that concerns it), with `proposal` a change proposal with its outcome, with `list` one section (beside `system` of that one), with `incident`, `metrics`, `search` the respective thing. Also in ordinary conversations and for other agents. |

**Sources** are addresses (`https://…`) that the conversation has actually read with `lumen_web_read`.
The server checks this against the receipt of the reading and enters its time as the reading date; a page
not read is refused.

**Current** are the findings since the last completed complete judgement of their system and everything that was
recorded after it (section “State check and questions”, “Judged completely”). The three states apply
until Lumen records them anew. If a run has reported, its entries are visible only after it has finished; until then
the previous state stays visible. If a run finishes with a report, the entries that it has superseded
or that an aborted reported run left behind are removed. A task records at most 400 entries.

**Other agents:** `lumen_infrastructure_read` stands in the account catalogue. A paired device with the
capability `services` reads it through Lumen’s MCP endpoint with
`lumen_server_read("lumen_infrastructure_read")`. Through this access the device can neither record findings
nor propose changes or run commands.

**Regular check.** A routine can, according to the rights of the person, read systems, record findings
and propose changes. If it reports a system as completely judged, that counts like any other check.
As in every run, the outflow guard rail applies. A connection entered as a system only reads.

## Data and interfaces

Migration `204_infrastructure.sql`, purely additive: `infrastructure_systems`,
`infrastructure_tasks`, `infrastructure_findings`, `infrastructure_plans` (no longer read or written:
it held plans that were only shown, and stays for the way back to the version before). Migration
`205_infrastructure_ssh.sql`, likewise additive: `infrastructure_systems` gets `ssh` (reference
to the access, not a secret), `collection` and `locked`, `connection_id` may be empty (exactly
one of the ways of access); new is `infrastructure_guides` (approvals). Migration
`206_infrastructure_api.sql`, additive: `service_id` (reference to the service connection, not a
secret), exactly one of the three ways of access, each service connection once per account. SSH targets
need no migration: they stand in `service_origins`. Migration
`207_infrastructure_changes.sql`, additive: `level` per system, `infrastructure_settings` (emergency stop per
account) and `infrastructure_proposals` (proposals; states as with service requests plus `expired`).
Migration `208_infrastructure_sources.sql`, additive: `source` per system, in
`infrastructure_findings` the kind `member` and the column `member_group`. Migration `214_infrastructure_depends.sql`, additive: `depends_on` per item. Migration `213_infrastructure_series.sql`, additive: `series` per proposal. Migration `212_infrastructure_deadlines.sql`, additive: `due` on items and findings. Migration `211_infrastructure_objects.sql`: table `infrastructure_objects` (RLS like the others),
nine areas for findings and plans; what was recorded as `member` is taken over into the new table,
after that the kind `member` and the column `member_group` are dropped. Migration `210_infrastructure_plan_runs.sql`, additive: `steps` per proposal; existing proposals
become plans with one step. Migration
`209_infrastructure_certificate.sql`, additive: `pin` per system (fingerprint of a recorded
certificate, only for the web interface).
Migration `218_infrastructure_actions.sql`, additive: `operation` per item (operation); a proposal
may be without a task (`task_id` empty) and then names part and action (`object_id`, `action`).
Migration `220_infrastructure_states.sql`, additive: `infrastructure_states` (per system or item and
state: level, sentence, readings), in `infrastructure_findings` `aspect` and `object_id` and the levels
`ok` and `unknown`, per system `standard`, `product` and `access_check`, per task `system_id`, per
proposal `finding_id`. The former column `infrastructure_objects.state`/`note` stays in the
database, the code no longer reads and writes it (only additive migrations).
Migration `221_infrastructure_unasked.sql`, additive: `infrastructure_allowances` (per system one
line with note, hash, task, part, who allowed it and when; RLS, `ON DELETE CASCADE` on system
and part), per proposal `allowance_id` and `unasked`, per system `notify`.
Migration `222_infrastructure_reader.sql`, additive: per system `reader` (the read-only access: SSH access with
checked user ID or service connection; empty for all existing systems).
Migration `223_infrastructure_free_plans.sql`: per proposal `risk`, `rollback`, `sources` (additive,
empty for all existing proposals); the check of the hash additionally allows an empty hash
for a plan whose changing line comes from no task. Existing proposals, approved
tasks and permissions stay valid unchanged.
Migration `228_infrastructure_call_bodies.sql`: `command` and `line` of a proposal (the first
changing line) may be up to 8000 characters long, so that a call with a body of up to 4 KiB has
room; only the limits grow, no row is rewritten.
Migration `230_infrastructure_groups.sql`, additive: per system `groups` (at most eight) and
`operation` (operation of the system itself, `unknown` for all existing ones), per task `systems` (the
systems that the task names).
Migration `433_infrastructure_assessed.sql`: new table `infrastructure_assessed` (per run and system,
or without a system for the whole inventory), filled from the earlier check runs; the column
`infrastructure_tasks.kind` is dropped. It checks itself that after the rewriting the same findings and
vendor notices apply as before, otherwise it changes nothing. The column comes back only from the backup.
Migration `233_infrastructure_metrics.sql`, additive: four new tables `infrastructure_metrics`
(readings), `infrastructure_samples` (their history), `infrastructure_thresholds` (thresholds and
Lumen’s proposals) and `infrastructure_rounds` (removed again with migration 258), each with
RLS like the others; no existing row changes.
Migration `240_infrastructure_desired.sql`, additive: five new tables `infrastructure_desired`
(Soll and Lumen’s proposals), `infrastructure_desired_results` (the actual state per point and system),
`infrastructure_advisories` (vendor notices), `infrastructure_advisory_systems` (what they match,
with the version read) and `infrastructure_advisory_rounds` (removed again with migration 258), each with RLS
like the others, the links only to own systems and notices; no existing row
changes.
Migration `258_infrastructure_rounds_removed.sql`: removes `infrastructure_rounds` and
`infrastructure_advisory_rounds` (and with them `infrastructure_rounds.standing_id`) and adds
`infrastructure_tasks.standing_id` (the run that a window of a standing approval began). It
aborts with a message if one of the two tables has rows; no row is rewritten.
Migration `241_infrastructure_wishes.sql`, additive: one new table `infrastructure_wishes` (origin,
sender as the mail names it, wording, what Lumen made of it, state), RLS like the others,
a system only one’s own; no existing row changes.
All seven tables
have RLS with `user_id = lumen_uid()` like other personal data and hang with
`ON DELETE CASCADE` on account, connection, system, note or task. Existing data
stays untouched.

| Route | Purpose |
| --- | --- |
| `GET /api/infrastructure` | Systems with way of access, connection or service connection (title and origin) and tool counts, notes and tasks of their collection, current findings, plans, last check, free connections, free service connections (`services`, each with a first task or `null`), log, the first task for SSH (`intro`), whether the session can enter systems over SSH or web interface (`can_add_ssh`: browser), whether the account administers (`admin`) and for administrators the allowed search ranges (`ranges`) |
| `POST /api/infrastructure/probe` | `{address}`: check what answers there over SSH and HTTPS (browser; approved targets or administrator); 400 for no address or a disallowed one, 429 above ten requests per minute |
| `POST /api/infrastructure/requests` | `{origins}`: ask the server administration to approve targets (browser); answer with the number of administrators notified |
| `POST /api/infrastructure/scan` | `{range}`: which addresses of an allowed range answer over SSH or HTTPS (only administrators in the browser); 403 for a range that is not allowed, 429 above two searches per minute |
| `POST /api/infrastructure/accesses` | `{hostname, port, user, group?}`: create an SSH access, with `group` (location) with the key of this group (every account in the browser, target approved); answer with public key and fingerprint; 403 names the missing `ssh://…` |
| `DELETE /api/infrastructure/accesses/{id}` | remove an access that has not been entered |
| `POST /api/infrastructure/systems` | `{connection_id, name, kind, location}`, `{ssh:{access, fingerprint, group?}, intro, name, kind, location, source?}` or `{service_id, intro?, pin?, name, kind, location}`; with `reader: true` instead of `intro` the access is a read-only access (SSH: 409 for root or sudo without a password); `kind` is `virtualization`, `storage`, `firewall`, `switch`, `server` or `cloud` |
| `POST /api/infrastructure/systems/{id}/lock` | `{locked}`: lock or unlock the access of a system over SSH or web interface |
| `POST /api/infrastructure/systems/{id}/access` | access in the settings (only a person in the browser): `{step:"test"}` logs in and records the result; SSH: `{step:"address", hostname, port, user}`, `{step:"key"}`, `{step:"host"}` and `{step:"reader", user}` (new key for a second account, the read-only access) create a waiting access, `{step:"confirm", access, fingerprint}` takes it over after a passed login and only then deletes the old one; web interface: `{step:"pin"}` shows the certificate, `{step:"pin", fingerprint}` records it |
| `POST /api/infrastructure/accesses/{id}/check` | read user ID and groups of an own SSH access and check whether it can be a read-only access (person in the browser; stores nothing; 409 with reason) |
| `POST /api/infrastructure/systems/{id}/reader` | add a read-only access (person in the browser): `{own:true}` (the access of the system; only on “read only”), SSH `{access}` (waiting access from step `reader`), web interface `{service_id}` (second service connection to the same origin); SSH is checked beforehand, otherwise 409 with reason |
| `DELETE /api/infrastructure/systems/{id}/reader` | remove the read-only access; a second SSH access is deleted with it |
| `POST /api/infrastructure/systems/{id}/standard` | `{aspect, text}`: standard of a state; empty restores the default |
| `POST /api/infrastructure/systems/{id}/general` | `{location, kind}`: location and kind |
| `DELETE /api/infrastructure/systems/{id}` | remove the entry with findings, plans, approvals and SSH access |
| `POST /api/infrastructure/systems/{id}/level` | `{level:"read"|"confirm"}`: level of a system over SSH or web interface (browser) |
| `POST /api/infrastructure/systems/{id}/notify` | `{notify:"important"|"digest"|"inbox"}`: how the notification about findings of a check is delivered (person in the browser) |
| `POST /api/infrastructure/allowances` | `{proposal_id,line,hash}`: allow a step that ran with permission and was checked afterwards to run without asking from then on (only the person in the browser) |
| `POST /api/infrastructure/allowances/{id}/renew` | allow a paused permission again, as long as its task has the allowed content |
| `DELETE /api/infrastructure/allowances/{id}` | take back a permission at once |
| `POST /api/infrastructure/proposals/{id}/approve` | `{plan}`: the owner’s permission for exactly this plan, as shown (browser or phone; `plan` is the hash from `GET /api/infrastructure`); answer `executing`, the outcome follows in `GET /api/infrastructure` |
| `POST /api/infrastructure/proposals/{id}/approve-series` | `{plans:{id:plan}}`: one permission for exactly the open plans shown of the same run (browser or phone); they run one after another |
| `POST /api/infrastructure/proposals/{id}/decline` | refuse (browser or phone) |
| `POST /api/infrastructure/actions` | `{object_id, action}`: shows the line of an action (`start`, `stop`, `restart`) on a part; with `line` and `hash` from this preview the permission (browser): answer `executing`, then the check afterwards |
| `POST /api/infrastructure/stop` | `{stopped}`: emergency stop of the account (on: browser or phone; off: browser) |
| `POST /api/infrastructure/desired/{id}` | `{name, points}`: confirm or change a Soll (only the person in the browser); replaces the confirmed one of the same kind or group |
| `DELETE /api/infrastructure/desired/{id}` | discard a proposal or remove a Soll (browser) |
| `POST /api/infrastructure/advisories/{id}/dismiss` | “Does not concern me”: put a vendor notice aside (browser) |
| `POST /api/infrastructure/wishes/{id}/decline` | “Decline”: put an open request aside (browser) |
| `POST /api/infrastructure/guides` | `{system_id, note_id, hash}`: approve a task |
| `DELETE /api/infrastructure/guides/{id}` | take back an approval |
| `POST /api/infrastructure/tasks` | A button of the app: a fixed task text (`order` with `systems`, optionally `finding`, `note`, `proposal` and `prompt`: check state, get to know, draft or run a task, read in the inventory, patch all systems, fix a finding, prepare the update, prepare a request) |

All routes require the area `services`, creating a task additionally the
ordinary task admission. The answers contain title and origin of a connection, never
path, headers or tokens, and of an SSH access only name, address, fingerprint and
public key. The code runtime offers `/system-access` for this (create, read,
run, remove), each call bound to the account of the owner; changing access, renewing keys
and pinning the host key again manage with these four (a waiting access is
created, logged in with, entered, the old one removed).

Everything that comes from systems, logs or documentation is stored as limited plain text
(title 200, text 4,000, way back 2,000 characters, 30 steps, 10 sources; no control characters) and
shown without HTML, Markdown or images. Only the checked source addresses are linked.

## Testing

- Block 2f, stage 2, `tests/test_infrastructure_wishes.py::test_a_wunsch_from_a_mail_is_prepared_never_a_yes_and_a_sender_that_only_looks_known_is_marked`:
  three mails are recorded as requests, the sender comes from the mail (a different value
  is refused), known, look-alike and unknown; another account sees nothing; “Next” for a
  look-alike or unknown sender 409, for a known one a run of the app whose text names nothing of the
  request except the ID and which reads it with `lumen_infrastructure_read`, without a proposal; the old kind
  `wish` and its field 422, wrong system and foreign ID 404; “Decline”; passed on in conversation
  (known by the name), from the person themselves (without a system: one task over several systems), unknown. Rust: `infrastructure_wishes::tests` (sender line, check). Browser:
  `web/tests/infrastructure-wish.browser.js`.
- Working on a request, `tests/test_infrastructure_wishes.py::test_the_run_that_records_a_wunsch_from_a_mail_proposes_the_plan_and_it_waits`:
  an ordinary conversation reads a mail of a person of the house (an account on this server, no contact), records the
  request, reads the system, proposes a plan that waits for the permission and saves the answer as a draft; the
  request the plan names is prepared by that run (“Next” then 404), one of an unknown sender stays open.
- Block 2f, `tests/test_infrastructure_desired.py::test_a_soll_is_confirmed_by_the_owner_and_every_check_tells_a_deviation_and_a_change_not_by_lumen`:
  Lumen proposes a Soll (unknown group 404, duplicate point 422), a finding for a Soll not yet
  confirmed is refused; another account does not see or confirm it; after the
  confirming the check reads the Soll through the tool, a point that does not hold is a finding;
  if someone else changes the system, the finding says “not by Lumen” with the earlier actual state, and a
  point that still holds but is read differently gets a finding of its own from the server; after
  a plan of Lumen the same change is called “by Lumen”. `test_a_herstellermeldung_fits_only_a_system_whose_version_was_read_and_its_update_needs_a_yes`:
  a notice matches the system on which 24.7 has been read, not the one with 24.7.3, not with an
  unread version and not without a page that was read; another account sees nothing; “Prepare the
  update” is a task over the matching system with the notice as data, without
  a proposal; “Does not concern me” stays; the next check without the notice releases the assignment.
  Rust: `infrastructure_desired::tests` (comparison of actual states, points), `infrastructure_advisories::tests`
  (a version as a whole). Browser: `web/tests/infrastructure-desired.browser.js`.
- Block 2g (outposts), `tests/test_infrastructure_outposts.py`: the real program `lumen-outpost` behind a
  TLS forwarding in front of the test API; wrong key → program ends with 3; first connection reports the
  SSH key; enter a system at the outpost (host key read through the outpost); reading line through the
  outpost; allowed plan run; changing line with a forged hash or without a plan refused by the outpost,
  nothing changed; in the directory only `outpost.json`, `token`, `id_ed25519(.pub)`; revoked → program ends with 3, reading
  refused (“revoked”). `test_outposts_belong_to_their_bestand_and_take_no_token_twice`: only the hash of the
  key stored, a foreign inventory sees/revokes nothing, without/wrong bearer 401, another SSH key 403,
  revoked 401. Rust: `lumen_outpost::tests` (plan hash as before, changing line only with a matching plan,
  scan without a line), `infrastructure_outposts::tests`.

- Block 2g, `tests/test_infrastructure_shares.py`: without sharing, 404 for every request with a foreign ID;
  sharing only to an active account, not to the person themselves; “read” sees the systems, not the
  free connections and service connections, gets no waiting plan as a notification; allowing and refusing with
  “read” 403, without `?owner=` 404, from strangers 404; allowing with “change with permission” runs, `decided_by`,
  `decided_name` and change log name the person, the copy of the notification names all
  who were informed and is resolved with it; emergency stop on with “read”, off only with “change with permission”; approval,
  level and sharing with “change with permission” 403, with “manage” the approval carries the name; removed,
  left by themselves or person blocked: 404. `test_nobody_reads_a_credential_and_who_manages_replaces_it`:
  no page contains a key; replacing with “change with permission” 403, too short 400, with “manage”
  ok, not returned, stored encrypted, the device sees the new key afterwards.
  `test_a_dauerfreigabe_is_given_by_who_manages_and_soll_meldung_and_wunsch_by_who_may_change`:
  giving, resuming and revoking a standing approval with “read” and “change with permission” 403, with
  “manage” it carries the name (`granted_by`, `revoked_name`); “Wakes you” only with “manage”;
  Soll and vendor notice with “read” visible and 403, with “change with permission” decided; a request
  not visible for “read”; if someone loses “manage”, the standing approval is paused and “Without asking”
  is taken back.
  Rust: `infrastructure_shares::tests`, `a_mitteilung_says_how_it_went_out`.
- Block 2e, `tests/test_infrastructure_standing.py::test_only_the_plan_of_the_run_its_window_began_for_its_systems_runs_under_a_dauerfreigabe`:
  in the same window, with the same task and the same limits, only the plan of the run that the
  window began runs, for a system that this run names (control: runs). The following wait for permission: a
  system outside the standing approval, a system that was on “read only” when the window began, the second
  system with a maximum of 1, a line of another task, a free line, a plan without a way back or
  without a check before, a follow-up turn in the conversation of the run (also from the app), the repeated task, a
  run from before the resumption, the run of a routine about the same task, after the revocation.
  `test_a_dauerfreigabe_runs_alone_within_its_window_and_limits`: a run over two systems, the first
  plan runs alone, the second waits; outside the window, after the end date and an ordinary
  question wait too.
  In the same place the individual cases of the binding, each with a counter-check with the condition loosened: a system that
  is set to “read only” or locked after the window began (nothing proposed; a plan already accepted
  is not sent); a call over several systems without judgement and, with a maximum of 1, only the first call;
  the run of a revoked standing approval under the newly given one; a co-managing person (follow-up turn and
  repetition: refused by the server in this state, 403/404); a second proposal after “paused” without
  resumption; a source-code guard that only `infrastructure::timed`, called by `infrastructure_standing::window`
  with a standing approval, writes `standing_id`.
- Block 2a, `tests/test_infrastructure.py::test_groups_one_plan_over_several_systems_and_an_action_at_the_system_itself`:
  groups per system (spelling, spaces, at most eight, invisible character refused), the page
  shows them; a plan over three systems (check before, restore point `before`, change, check afterwards,
  way back `back`): way back before the change, role on a reading line, a system on “read only”
  (nothing proposed, `systems[1]` named), a single system in `systems` and `systems` with
  `system_id` refused; three proposals with one `series` and the same lines; allowing with a
  wrong hash for one of the systems 409, nothing ran; after the one permission: first system run
  (way back skipped), second failed and reverted, third not started; “Restart”
  and “Stop” on the system itself with a check afterwards, operation on the system; “Delete” on the system 422,
  a system on “read only” 403.
  `tests/test_infrastructure.py::test_the_check_of_several_systems_is_one_run_that_names_them`:
  one task names the systems, two checks can run side by side, the finished one replaces
  the findings of exactly its judged systems; the same request twice is the same task.
  `tests/test_infrastructure_assessed.py`: the report only with three states of this run, visibility
  during a run, order of two checks, “Last checked” after a routine;
  `tests/test_infrastructure_assessed_migration.py`: migration 433.
  `test_patching_and_a_task_on_several_systems_are_one_run`: patching the
  named systems in one task, “each plan needs its own permission”;
  a task on two systems in the order of the page, named after its note.
  `tests/test_infrastructure_routines_migration.py`: migration 434. Rust:
  `infrastructure_settings::tests` (group names), `infrastructure_changes::tests` (role in the hash,
  stored `back` and listed role `back` give the same hash). Browser:
  `web/tests/infrastructure-groups.browser.js` (groups in the inventory, “Check group”, groups on the
  system page and in the settings, “Restart” on the system itself, one plan for two systems with
  one permission, “Where it stands at each system”; four themes, 1440 and 390 px).
- Body, `tests/test_infrastructure.py::test_a_changing_call_of_a_plan_carries_the_body_lumen_wrote_after_one_yes`
  and `web/tests/infrastructure-body.browser.js` (see block 1c below).
- Block 1c, `tests/test_infrastructure.py`: plan from no task with a source never read, without
  risk, before the system was read, without `kind`, without a check afterwards, with a pipe in a reading line and with
  a backtick refused; proposed without a source and shown as “no source” (09.12.2026,
  `test_a_plan_may_rest_on_no_page_and_says_so`; there also the check against the return of the duty); proposed, nothing runs; the page shows every line with kind, origin,
  source, risk and way back; different hash, hash of another plan and allowing without a hash refused;
  after the one permission exactly the three lines run, change log “Plan by Lumen” and “From no
  task”; “Without asking” for a line only from a plan refused; refusing changes nothing;
  lock and emergency stop halt such a plan too; “Keep as a task” only for a
  plan that has run; over the only read-only access no such plan either. Existing tests of the plans from
  tasks unchanged, only with the hash when allowing. Rust: `infrastructure_guides::tests` (form of a
  free line; body of a free call up to 4 KiB, only JSON object or list, no invisible
  character, also not as an escape), `infrastructure_changes::tests` (hash bound to lines, order, kind
  and system, a different body is a different hash; nothing from a plan without asking).
  `tests/test_infrastructure.py::test_a_changing_call_of_a_plan_carries_the_body_lumen_wrote_after_one_yes`:
  body word for word in the line and in the hash, allowing a plan with a different body 409, over 4 KiB, not
  valid JSON, not an object and an invisible character as an escape refused, after the allowing exactly
  this body arrives once at the device. Browser:
  `web/tests/infrastructure-plan.browser.js` (allow dialog, wide and 390 px).
- `tests/test_infrastructure.py`, read-only access: root and a command allowed through sudo without a password
  refused (a simulated account on the throwaway `sshd`, no real sudo), user ID and groups before
  saving, a renewed check at the start of a run removes the read-only access, no first task, getting to know is at the same time the first check, free
  line with a pipe runs and stands in the log, proposal over the only read-only access refused,
  lock and emergency stop halt free reading, a renewed access check removes a read-only access with
  sudo, after that only approved lines again; read-only access next to the changing access (its own
  key, stays when further accesses are created, goes with removing, with a new host key and with
  the system);
  web interface only `GET`/`HEAD` below the origin; “drafted by Lumen” only for
  unchanged drafts from Lumen’s tool. Rust: `infrastructure_guides::tests` (free lines),
  `infrastructure_settings::tests` (judgement about `id -u`, `id -Gn`, `sudo -n -l`, `doas -n true`).
- `tests/test_infrastructure.py`: entering and ownership, RLS, paired device, guard rail over the
  run listener, the connector and a stand-in MCP service (reading tool works;
  changing, ambiguous and never listed ones are refused; continuation of the conversation stays
  bound), ordinary conversation unchanged. SSH against a throwaway `sshd` on the computer’s own
  network address with the real code runtime: account without administrator rights to an
  approved target, target not approved and loopback refused, withdrawn approval stops
  the execution; recorded host key, no
  private key in answer or file; command from an approved task runs; command that
  does not stand in it, of a draft or reworded, is refused; changed note makes the
  approval invalid; `ändert` is refused; placeholder with special characters is refused;
  locked access; changed host key; draft outside the collection waits; another
  account; approval only for the content shown; log. Group key: second system of the
  group with the same key under its own access, wrong information about the key and foreign
  group refused, another account gets another key, removing leaves the key
  with the others. Web interface against a
  stand-in TLS service over a real service connection: call from an approved task
  runs (`GET`, `HEAD`, placeholders); call not listed, other method, own address,
  „ändert“, placeholder with special characters, lock, withdrawn
  target, service connection not released for tasks or revoked and another account refused;
  only the allowed read accesses arrive at the service; no credential in answer, page, log,
  work steps or tool bookkeeping. Pages when reading: HTML start page with title and
  generator arrives as a page, script and instruction in the HTML only as data (no script text, nothing
  changing at the service), text as a page; redirect to the same origin followed (at most three,
  the fourth only named), to a foreign one not (nothing arrives at the foreign target); page over
  1 MiB cut after 1 MiB, answer after 15 seconds discarded; key sent in a custom
  header and in no page.
  Checking an address: without approval no connection (nothing arrives at the stand-in service); the
  administrator sees SSH greeting and web answer, what is sent is a `GET /` without a credential;
  a service without valid HTTPS does not count as a web interface; approved target for every
  account; loopback, link-local and unspecified addresses as well as inputs that are no address
  refused; throttle; a service connection with the one operation `GET /` yields the first task.
  Changing: a proposal runs nothing; level “read only” accepts no proposal; execution only
  after permission in the browser or on the phone, once; allowing by another account and a paired device refused, no
  tool for allowing; expired, refused; changed task, withdrawn target, lock, level
  back, emergency stop between proposal and allowing; a different line or different values than proposed;
  second change at the same time; failed command; changing call with the body of the task,
  a different body than in the task counts as a line from no task, HTTP 500 as unclear; notification of the server; entry in the
  change log; no credential in preview, log, notification or note.
  Recorded certificate: checking an address names the fingerprint of a self-issued
  certificate without sending a request; entering only with the certificate shown now;
  a call with a recorded certificate arrives; another certificate sends nothing; the same device
  without a recorded certificate is not reached.
  Request approval: notification for the administrator with the targets, none at the requester, nothing is
  approved by it, wrongly written targets refused, throttle. Recognised kind replaces the
  chosen one.
  Network search: only administrators, only in an allowed range; too large, wrongly written and
  not allowed networks (loopback, link-local) refused; throttle; a removed range is no longer
  searched.
  Plan: steps in order after one permission; plan without a changing line and with more than twelve
  steps refused; the first failed step ends the run, the following one is not
  sent; a task changed during the run stops it; the change log names the one
  permission and every step. Run over two systems: order after one permission, second plan per system
  in the same run and plan without a run refused, a failed plan leaves the next system
  untouched.
  Inventory: items recorded in batches and updated, foreign system and unknown area
  refused, the reading tool gets numbers instead of items, a complete list removes what
  is no longer named, removing the system removes its items; day on item and fact,
  deadlines for the reading tool; what an item needs, search of the reading tool in both
  directions, more than ten names refused. Sources: system entered as a source
  (not over MCP); wording of getting to know and reading in. Buttons with a fixed task text
  (`test_the_buttons_with_a_text_start_a_task_that_may_what_it_might_before`): own, watched task,
  approved line runs, change does not, proposal only on “change with permission”, foreign system, foreign and
  replaced finding refused; `tests/test_one_run_path.py` holds that Rust does not know the name of a
  text.
  Actions: without an approved task „Steuern“ no action; kind without a line, system on “read
  only”, another account, paired device, unknown action, unknown part and name with
  a space refused; the preview runs nothing; a different line or different content than
  shown runs nothing; start and stop run, the check afterwards reads again until the
  part is stopped, and counts the output instead of the exit code; operation on the part; entry in the
  change log; no notification; reading in again without a value leaves the operation standing;
  emergency stop; changed and newly approved task. Round 2: restore point with the name of the
  owner and recorded on the part, wrong or surplus values refused; reverting
  with a restore point before, a failed check afterwards and the way back sent, with a passed
  check afterwards without a way back; deleting with a restore point before, “no longer there” and part
  out of the inventory; deploying with a value, a taken name refused, new part in the inventory with
  its actions; several parts one after another, one part, foreign action and different content
  refused; change log with “Delete for good”, “Create” and way back.
- Cargo: `infrastructure_changes::tests` (outcome of the check afterwards), `tls_pin::tests` (fingerprint, only exactly this certificate),
  `infrastructure_probe::tests` (input to fixed targets, short plain text),
  `service_config::tests` (spelling of the SSH targets and the search ranges),
  `infrastructure_guides::tests` (format, calls, bodies, placeholders, hash),
  `infrastructure::tests`.
- `tests/test_infrastructure.py`, three states: state per system and item with readings, finding per
  state with an item, invalid forms refused (finding without a state, security of an item, old
  single state), security of an item unknown, stopped not measured, standard with a default and
  own sentences on retrieval, location and kind, the check of one system supersedes only its findings,
  `fix` only with a finding. Trust boundaries on the real throwaway sshd, one test each: new address (device
  and another account refused, wrong user: nothing taken over, old access stays), new
  key (before the entering the login fails, nothing taken over; afterwards taken over and the
  old one deleted), different host key (without or with a wrong comparison nothing taken over,
  locked nothing); pinning the certificate again only with a compared fingerprint.
- `web/tests/infrastructure-system.browser.js`: system page after the draft (three states as
  tabs, the most urgent first, arrow keys, readings, findings with “View plan …” and
  “Fix …”, standard, findings without an assignment, parts with three states, storage, tasks,
  recent changes, no access and no “Remove system” on the page), plan with
  “backs up/changes/checks”, page of a part (security unknown with “Add as system …”,
  security of the system of the same name, stopped not measured), all five settings areas with
  their procedures, web system with a certificate, old system with “Set up again”, narrow view.
- `web/tests/infrastructure-design.browser.js`: fixed surfaces when switching the view, in the view
  of a system and in the dialogs, plain text, no control without a function, the dialog
  “Add system” in its steps (SSH with its own and with a group key,
  web interface with an existing service connection and with a token including target approval by the
  administrator, web interface with a recorded certificate, source with reading in, network search with a list to tick and devices one after another, MCP, target not approved, discarded access, “Looks good”
  and “Review later”), inventory under a source in list and system view, inventory with 136
  items (areas with number, loading more, search, “Only what is not in order”, page of the part, everything as
  plain text), “Today” with what is waiting and coming up, “Needs” and “Needed by” with a jump to the item or system, deadlines by date with
  expired and near ones,
  viewing a task,
  approving and taking back, preview of a proposal with running and refusing, preview of a
  plan with all steps, one permission and the outcome per step, preview of a run over two
  systems with one permission for all, level,
  emergency stop, lock, having a task drafted, actions (operation in the list, buttons on the line depending on
  operation, run dialog with line, check afterwards and what is affected, result, “your click” in the
  history, emergency stop locks “Run”, “read only” with reason, missing task with having it
  drafted; “Lumen cannot do this here yet”, selection of several parts with a skipped one, restore point
  with a name, reverting with a restore point before and way back, deleting with a typed name,
  deploying with and without an approved task), tasks (one per task name, choosing systems, running,
  a new task for several systems free or from a template, creating as a routine), check, question, themes, narrow view.
- Known limit: a current `sshd` slows down a source that connects often without
  logging in (`PerSourcePenalties`). Many checks of addresses and key queries in a short time against
  the same system can therefore temporarily yield “does not answer”.
- Not tested: a network search in a real network (the server test asks only the computer’s own
  address), checking an address against a real device and from inside the cluster, a run with a real model and real system (also: whether the model drafts usable
  tasks in the required format), a network device without a POSIX shell, the code runtime
  in the container. How the engine shows a refusal to the model is documented only by the log.
