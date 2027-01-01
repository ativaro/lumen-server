# Lumen Inbox

The shared Panorama interface offers mail, calendar, personal tasks,
contacts, rules, accounts and settings. Desktop and mobile use the same
server data and business functions. Changes in this source are available on a server only after the
corresponding installation acceptance.

For [Proton Mail, Calendar and Contacts](inbox-bridges.md) there is an
experimental setup path. The connection test and the
switch to a new Bridge version are described there too.

## Layout (design of 21.11.2026)

Mail, Calendar, Tasks and Contacts are switches beside the title.
Rules, Accounts, Settings and “Read offline” are in the menu “Set up”.
On the left, mail shows only “New message”, four folders (Inbox,
Drafts, Sent, Archive), “More folders” with the other seven and the
mail account. Search, filters, sync state and the list menu (refresh,
keyboard shortcuts, mail folder, labels, saved searches) belong to the list. The
bulk actions appear as soon as a mail is ticked. On wide views
the list stays beside the opened mail; below 1000 pixels one view
at a time is visible, with “Messages” as the way back.

Subject, sender, actions and mail share a central column of at most
1040 pixels (since 24.11.2026; 760 before). A mail with a fixed width, such as a
newsletter of 600 pixels, is enlarged until it fills the column, at most
1.5-fold and never so far that anything would be cut off. A mail without a fixed
width and a text mail read at their own size with a line length of at most around
820 pixels. If the mail is wider than the column, it is shrunk as
before. In front are “Reply” (beside it “Reply all” and
“Forward”), “Discuss with Lumen”, archiving, trash and
“Snooze / Follow up”; everything else is in the menu “More”. Hidden and
failed images keep their place as a quiet area; “Load images”
stands above the mail, a failed image offers “Reload”.

“Always do this …” in the menu “More” takes one sentence, lets Lumen
draft a rule from it (the same proposal path as “Adjust with Lumen”)
and saves it paused with the sender and this mail as an example.
It is then tested and switched on in the opened rule.

Under the actions the opened mail names what hangs on it
(`GET /api/inbox/messages/{id}/links`, only your own rows, otherwise 404): the rule
that ran for this mail (without test runs), with a way to its history, and
under “Linked” the tasks, appointments, notes,
project links, project tasks, conversations and filed attachments made from the mail. Handovers
are read from their receipts; a target deleted later therefore stays
as a link. Devices without the Code right see the links without the rule line.

## Emptying the trash at the mail provider

In the **Trash** folder of a mailbox, **Empty trash** and **Delete for good** delete at the mail provider. There is no
way back, and other mail programs lose the mails too. Only your own click does this: no run, rule, mail check or tool.
Lumen asks first, naming the number and the newest subjects, and deletes exactly those; what arrives later stays.

- It needs a server that marks its trash folder as such and can delete single mails (`UIDPLUS`). The folder assigned
  under **Accounts → Trash** has to be that one. Otherwise Lumen says so and changes nothing.
- Gmail over a service connection does not allow it: empty the trash in Gmail.
- If the connection breaks off, Lumen says what is gone, or that it does not know. It never deletes a second time by
  itself.
- Lumen's own copies of these mails go too. Tasks, notes and files made from a mail stay, and so do conversations about
  it. Offline copies on your other devices expire after seven days.

## Opening without waiting (24.11.2026)

Every fetch from the mail server costs connection, sign-in and folder selection, around
1.2 seconds measured on production. The list therefore fetches in the background, in advance, the mails that
are likely to be opened next (from the open mail downwards, otherwise from the start
of the list, up to 25): five at a time in one
mail server session through `GET /api/inbox/messages/ahead?ids=…` (at most eight
references of one folder, rights as for the single fetch, nothing is marked
as read). They lie only in the memory of the opened page (at most 64
mails and 16 MB, as before); there is no new storage on the server.
A mail held this way appears at once on the click, its state (labels,
follow-up) is then brought up to date from the server. “Mark as read” runs
after display and no longer delays the mail. Everything that addresses the mailbox
runs in the browser in one queue, user actions before fetching in advance.
Images of a mail wait on the server for one of the four fetch places (up to 20
seconds) instead of being rejected at once on the fifth simultaneous fetch.

Since 30.11.2026 the first five mails of a freshly opened list come
along with it: `GET /api/inbox/accounts/{id}/messages?…&ahead=5` reads in
the same mail server session their structure in one command and their text parts in
one command per kind of mail (usually one) and returns them under `ahead` as
complete mails, like the single fetch. Limits: at most five mails,
2 MB of text and 2 seconds; attachments are not read, `BODY.PEEK` marks
nothing as read, and what does not fit, the browser fetches in advance as above. A
mail arriving while opening moves into the list through the sync and
is fetched in advance in the same way. Until now the five needed a second session after the
list: in the test with a simulated sign-in (1 s, 40 ms per command) they are readable after
1.5 instead of 3.6 seconds; in return the list appears 0.16 seconds later.

## In conversation

“Discuss with Lumen” on the opened mail (in the other areas “With
Lumen” in the header) opens the conversation, hidden at first. On wide views
it stands to the right of the opened content, level with its start.
Hiding keeps the conversation and unsaved input. On narrow
views “Content” and “Lumen” switch between the two surfaces. The
expanded action menu moves neither the “More” button nor the mail text.
It offers “Save in Notes”, “Add to project”, “Create task”,
“Create event” and “Create project task” through the existing
handovers. Notes takes over the mail as a copy, the project receives a
private link to the original. The actions in the Lumen conversation, by contrast, refer
to its result.

Mail, Calendar, Tasks, Contacts, Rules, Accounts and Settings use
the same conversation building block. Saved selected content is resolved on the server side
under the current rights; not yet saved input and
account passwords are not passed to the model. The conversation history stays
assigned to the respective content. It uses normal personal
Assistant tasks with tools and skills, streaming and the existing permissions.
Device sessions need both Inbox and task rights. Workers check
original device permissions and current sources under RLS again. The internal
Inbox context copies cannot be forged through public context parameters.
They are inherited internally and not output as an additional public attachment
kind. Existing native chats can continue the conversation with their usual
attachment contract; the source link leads back to Inbox.
There is no new data model and no rewriting of existing data.
The finished private context copy stays readable and hideable in the history
when the original is removed. Every new execution checks the source again;
the current Inbox and task rights of the reading device remain a precondition.

“To Notes” saves the editable answer with a source link and, at first,
with Lumen access switched off. “Assign project” links the original content;
it grants project members no mailbox access. Both steps can be
taken back; Notes uses the existing trash. “Tool” offers
the actually stored Code tools. Lumen reads the chosen
version with `lumen_tool_read` and uses its instruction in the same conversation,
without starting a second model task. Changes to the tool and
withdrawn Code rights are rejected. Attachments are accessible through
`lumen_inbox_attachment_read` in the shared isolated document reader.

## Writing and replying

Replies open directly under the original mail; the original stays expandable.
New messages have a quiet writing place. Both use the same
editor with bold and italic, attachments, Cc/Bcc and direct **Send**. The separate
step “Save and review” is gone. “Send” releases exactly the displayed,
last saved revision including recipients, account and attachments.

Input is saved automatically after a short pause in writing, even with still
incomplete recipients. Incomplete addresses block sending.
Closing keeps the draft. On save errors the input stays visible and
switching source stays locked; a confirmed save overwrites no characters
typed in the meantime. Repeats after lost answers use
the same ID and revision. Competing changes are rejected: when Lumen, a routine
or another device has written on an open draft, the window shows that version
before anything is saved or sent and says so; what was typed since the last save
stays.

Direct sending gets a real window of eight seconds to take back; only
then may the worker send. “Send later” stays optional. The draft in the
trash keeps text and attachments and can be restored. A sending already
begun or unclear is not triggered again automatically.

Lumen can be switched on. While writing, the normal Assistant task reads the
currently saved draft version, with the target behind each link; input in progress
is saved before that. Bcc addresses do not go into this conversation context. A
result is copied into the editor only with “Use in message”, which keeps the
signature and is not offered after a turn in which Lumen changed the draft itself.
It sends no mail. When
reading, “Edit as reply” opens the same inline editor. Quick analyses remain
on the right under “Earlier quick analyses”. Server confirmation means acceptance
by the mail server, not a confirmed delivery to the recipient.

## Setting up a mail account

Under Accounts → Add account the setup begins with the e-mail address.
Bluewin, Infomaniak and iCloud have documented TLS specifications; known
address domains are recognised. For your own domains the provider can be chosen.
Account name and user name at first equal the address. Differing details
and own server ports are under More settings. With another
provider, administrators can enter the servers manually or select **Find servers**.
Lumen Server looks up the domain after the @ in DNS (SRV) and, if needed, checks
the domain’s HTTPS Autoconfig files. The lookup sends neither the mailbox name
nor the password. Review the suggested hosts, ports and encryption before connecting.
Other users can only select targets that an administrator has already approved.
On explicit connecting, missing targets are set up only with administrator rights
through the existing release path. Lumen checks receiving in the background.
You can also check SMTP sign-in under Accounts without sending a message.
If a check fails, you can correct the account under Manage. Credentials are not stored in the browser.

Google has only one way, the [service access](#gmail-through-a-service-access): no sign-in of
Lumen's own and no app password. Microsoft uses the existing OAuth registration if
it is set up. In the normal browser the first sign-in click opens the provider; after it remains
an explicit confirmation of the recognised account. The account name is optional.
The direct sign-in stays visible even without a finished registration and explains
the one-time server setup; there is no automatic switch to
password entry. Microsoft/Outlook has no Basic Auth fallback.
A missing provider registration still has to be set up by the server operator;
this change registers no external application and stores no
new client secrets. After a successful provider sign-in the browser opens
**Inbox → Accounts** directly for confirming the recognised address. On the desktop or phone
you switch from the external browser back into the original Lumen window.
There, open confirmations are visible under **Accounts** even after reloading.
Only the Lumen session in which the sign-in was started can show or
finish them. The deadline is ten minutes from the start.

Connection settings, signature and special folders of existing accounts are
collapsed. Existing values and credentials are not changed by this.

Provider documentation, checked on 29.10.2026:
[Swisscom](https://www.swisscom.ch/de/privatkunden/hilfe/e-mail/einrichten.html),
[Infomaniak](https://www.infomaniak.com/en/support/faq/521),
[Apple](https://support.apple.com/102525),
[Microsoft](https://support.microsoft.com/en-us/outlook/pop-imap-and-smtp-settings-for-outlook-com).

If a provider ends the sign-in or the server rejects the password, Lumen reports it
once, does not sync the account any more until the new sign-in and then carries
on by itself. With temporary disturbances the intervals grow up to at most one hour.

### Accounts of the earlier Google sign-in

Mailboxes, calendars and contacts that still hang on Lumen's earlier Google sign-in are dormant:
Lumen asks Google nothing for them any more and changes nothing of what is stored. The person
sees this on the account and once as a notification. Released or scheduled mails on such a mailbox
become drafts again, the notification names them. “Connect again” leads to the service access; if
you connect the same address, old links and the signature stay usable. Rules on the old
mailbox stay on but do nothing until they are switched to the new one.

### Checking a connection

After saving an account, Lumen reads the first Inbox header page, discovers
calendars or requests one page of address suggestions. You can leave the
screen during this read. Accounts shows how many calendars or how many mails on
the first page the read returned (“at least” when there is a further page) and,
for mail, the date of the newest entry when available. For contacts it only says
that the read worked. The check stores no subjects, senders or contact details.
A successful read says nothing about sending mail. For a mail server with a
password, saving also checks IMAP and SMTP without sending anything, and the
account says so while one of them does not work; “Check connection” repeats it.

A later read failure replaces the successful result: a read of the whole mailbox
or calendar made by the person or the background, not one inside a task, not of
a single mail folder, and not of a period that is too large or whose calendar is
gone. It shows Lumen's reason or, marked as such, the service's own words, since
when reads have been failing, and whether to try later or to check access and
permissions with the provider. “Check again” starts a fresh read. Success clears
the reason and date. If the sign-in has expired, sign in again instead. The
server keeps this result separate from sync scheduling and sign-in backoff.
Existing accounts start with no read result until a read takes place.

### Gmail through a service access

A Gmail account can, instead of its own mail servers, carry a service access to Google's Gmail server
(`https://gmailmcp.googleapis.com/mcp/v1`); the sign-in belongs to the access, the account
only knows it. When signing in again you take the same Google account. “Connect Google account” creates it and leads through the sign-in
([Known services](remote-mcp.md#known-services)). List, folders, search, mail and conversation come live from Google; only
the references of the mails shown are stored. Read, star, archive, moving into a label,
spam and trash change the mail at Google, one call per mail; Google asks before the trash
every time, so it stays with the person. A call without a clear answer is not repeated.
Writing, replying and forwarding work as with every mailbox, at once with
“Take back” or later; reply and forward tell Google the number of the original mail,
when forwarding from the same mailbox Google takes original and attachments along itself (at most
25 MB per mail). If Google asks before sending, the mail waits until you have answered in the notification,
and then goes out exactly once; without permission it stays a draft. If no
clear answer came, the sending counts as unclear and is never repeated by itself. Runs get no Google tools from
an access that carries a mailbox: they use Lumen's mail tools and
only create drafts. You create labels in Gmail.

New mail is noticed by the same sync as for every mailbox, here only for the inbox: a search
`in:inbox newer_than:2d`, new is what no sync has seen yet. The first one only notes and triggers
nothing. Notices, rules, routines and waiting tasks read what it found and do not ask Google
again for that. After a pause Lumen searches correspondingly further back, at most 30 days;
what goes beyond that, a notification names. While you read, Lumen fetches the text of the next five
mails of the list, so that they open at once; they stay unread. Google's daily quota is tight (5,000 per application,
one search costs 10, one mail 1): the interval is the chosen fetch interval, at least 5 minutes per own
Gmail mailbox of the same application. If Google answers with “too much”, Lumen waits longer, up to one
hour. Triggers exist only for the inbox and only as long as automatic fetching is on.
A rule cannot put a mail into the trash, because Google asks in that case.

Google does not hand out the spam folder and attachments (for that “Open in Gmail”) and hides some
mails; Lumen names their number. A link to a mail of a removed account with the same address is looked up
on opening by its Message-ID; the old link stays unchanged.

## Mail and sending

Your own IMAP/SMTP accounts stay private. Mail servers are released by the administrator
with host, port and TLS method. Stored credentials are bound to
account and owner and encrypted with the separate service key;
the server operator can decrypt them. A different server or user name
requires entering the password again. Connection checks send no mail.

Mail supports provider folders, search, selection and select all, read and unread,
favourites, moving, archive, spam and trash. Special folders are assigned under
Accounts. Moving uses only confirmed IMAP MOVE with UIDPLUS;
an unclear operation is not repeated. A complete folder fetch loads
at most 200 folders; messages are loaded page by page. Rules and
notifications work in limited batches and keep their progress.

Reply, Reply all and Forward create an editable draft.
CC/BCC, signature, local attachments and deliberately selected original attachments appear
directly in the editor. Automatic saving sends nothing. The personal release binds
the displayed draft version, attachments, the account and the current device permission.
Immediate and scheduled sending run through the existing background queue.
A waiting sending can be cancelled until sending begins.

A draft Lumen makes (in a conversation, from a paired program or as a reply step of
an automation) carries the account's signature like one started in the app. A text
that already has it keeps it once.

Asked to pass a mail on, Lumen makes the same draft as Forward, with the original
and all its files. A Gmail mail forwarded from its own mailbox takes its files
along when it is sent; from another account they stay behind, and Lumen says so.

If Lumen cannot get through to the provider (no new access token, no signed-in
connection to the sending server), the provider has nothing of the message yet. It then stays
released, and Lumen tries again with growing intervals, the last time 55
minutes after its time. After that, and in any case after one hour, it comes
back for checking with a notification. A rejected or ended sign-in and
everything from the sender (`MAIL FROM`) onwards lead, as above, back at once or stay unclear.

SMTP data and attachments are transferred in blocks. Storage budget, actually
free storage and the size limit published by the mail provider remain
binding. A known rejection before DATA leads to a new check; a
connection abort after sending may have begun stays unclear and is never
automatically sent again. “Accepted by the mail server” confirms no delivery.
The sending history in Inbox is independent of the provider's Sent folder.
Sent attachments stay stored as private copies. Drafts in the trash
keep text and attachments and can be restored.

## Choosing attachments and completing addresses

“Attach” opens the shared picker: files or folders from the device and
Lumen Drive with folder tree, search, multiple selection and shown selected
files. Device folders deliver single files; no ZIP is created and
no local folder path is sent. The native folder selection appears only if
the browser supports it. The normal file dialog always stays available.

Drive uses the existing paginated holdings. A mail copy arises
on the server from the chosen, authorised file version with checked size and
SHA-256. It runs through the same encrypted attachment storage as local uploads.
Original, version and revision are kept as origin in the private draft;
the original stays unchanged. The copy remains its own mail attachment.
Repeats of the same selection ID produce no duplicate copy. A
device needs, in addition to the Inbox permission, its existing Drive permission;
missing permissions can be opened from the error message.

To, Cc and Bcc complete from personal contacts and known senders
of already loaded messages of mail accounts not revoked. Names and addresses
are merged; own account addresses, invalid addresses and duplicates
drop out. Selection by click, arrow keys and Enter; Escape closes the list.
Completion takes into account the recipient position and quoted names with a comma.
There is no LLM call, no new contact import and no mailbox fetch
per keystroke. Still unknown senders appear as soon as the related
messages were loaded through the normal Inbox paths. Rights and foreign access
are checked again on every search request.

## Message and attachments

Header, text and MIME parts are fetched separately. Message text is limited to a
visibly marked excerpt (512 KiB of encoded MIME part, at most
120,000 displayed characters). Large attachments do not prevent reading the mail.
Attachment sizes from the mail structure are transfer sizes including encoding.
An invitation that came without a file name (Outlook and Google send it as a `text/calendar`
part) is listed as `einladung.ics` behind the other attachments, unless a calendar file is
there already. Calendar files are read as text.
Downloads use fixed blocks, UIDVALIDITY and renewed rights checks.

HTML is displayed in an isolated, script-less mail document. External images
stay off at first. After explicit loading or a stored opt-in,
a same-origin endpoint fetches only known public HTTPS image addresses.
No cookies or private network targets; up to three HTTPS redirects are checked again for public targets before each fetch. Supported raster images
are limited to 8 MiB for this preview.

Reader opens an explicitly created Drive copy in the existing Reader.
A project handover links the copy; it does not change its access rights.
The source stays reachable for the original owner. Shared files
reveal no private Inbox source ID to other readers. Notes takes over its
own note with Lumen access switched off at first. Project tasks and
conversations take over deliberately confirmed text together with the way back. A mere project link
grants no mailbox access. Every target area needs its own
device permission.

## Lumen, rules and notices

Earlier quick analyses (summarise, prepare a reply and next steps)
remain normal text processing tasks without tools. The current “With Lumen”
conversation, by contrast, uses the regular tools and skills. The task contains an explicitly
marked mail excerpt, no credentials or automatically loaded attachments.
Account, device and opt-in revocation are checked again before execution and publication.
Results are shown as proposals; no automatic
sending and no automatic taking into memory.

Rules support sender, subject and attachment name as well as moving,
marking as important and follow-up the next morning. A preview changes nothing.
Activation and editing start with mail arriving in the future.
Rules run in a fixed order; unclear effects and a change of the
UIDVALIDITY pause processing for checking.

Optional notices concern new mail, snoozed messages and native
calendar reminders. The quiet time of Lumen Notification postpones the output, stable source keys
prevent repeats. Existing delivery categories are not switched over.
A follow-up date ("Nachfassen am") reminds once without any opt-in. It is made only outside the
quiet time, so a date moved or removed until then stays silent, and it says so when newer mail of
the conversation is in the inbox. Dates that were due before the update which brought this, or
before a restore, do not ring.
A reply to a mail that waits for one is told without any opt-in, as soon as the background fetch
finds it, and ends the waiting and the date; an automatic answer (`Auto-Submitted` other than
`no`) does not. Over a Google connection no such header can be read: the reply is told, the waiting
and the date stay. Where every new mail is told, the reply is told as that. A mail from the mailbox's own
address (a follow-up with a copy to oneself) is neither a reply nor new mail in the conversation.
A personal task with a due date reminds once on that day without any opt-in, also without an
Inbox account ([date reminders](household-contract.md)).
Automatic analysis is its own opt-in. Polling, time zone, start of week,
default account and external images can be controlled under Settings.

## When new mail appears

The worker holds one IMAP `IDLE` connection on the inbox of every mailbox it reads over
IMAP; there is nothing to set up. When the server says that mail arrived, the inbox is read
at once, and the rules, routines and notices that wait for new mail start. The connection
only says that there is something to read: reading, filing and telling stay with the same
sync as before, with the same rights.

The polling interval stays. It covers the other folders, whatever a lost connection missed
and servers without `IDLE`. Mailboxes of a Google access have no such signal and keep the
interval. A mailbox that is only fetched by hand has no connection. A lost connection is
opened again with growing pauses, up to five minutes.

## Limits and connecting

HTML mails keep their original design with tables, fonts, colours and image positions in a separate, same-origin document. The empty frame `/inbox-message.html` is script-less and isolated by sandbox and CSP; foreign scripts, forms, frames, active attributes and unsafe links are removed. Only already released image addresses get blob URLs from the protected server fetch. External stylesheets, font downloads, direct remote images and connections from the mail document stay blocked. Lumen controls lie outside the mail. Text selection for Compose is kept.
Title, sender and mail frame begin on the left at the same line. Automatically loaded or individually released images stay exclusively in the limited RAM cache of the open account; on account change it is emptied. Image errors can be retried. Fixed newsletter widths are shrunk to the available view if needed.
Tables and previews hidden by mail CSS keep their original behaviour. Mail headers are read in one limited
collective request. Messages already loaded are shown again from the existing memory when switching within
the open mailbox;
account change and removed list entries do not keep this content accessible.

Microsoft offers a direct sign-in under Accounts. Inbox opens the
system browser; after the sign-in the recognised e-mail address is explicitly confirmed in the original
Inbox session. Password sign-in and CalDAV stay available for other
providers. Google is not connected here but through its own
[service connection](#gmail-through-a-service-access). The direct sign-in first connects the mail account;
native private and shared Lumen calendars are available independently of it.
Proton needs a Proton Bridge reachable by the server and
secured in a trustworthy way; the personal
desktop Bridge is not exposed automatically.

### Registering a Microsoft application

Use the Copy buttons for the name, redirect URI, Microsoft Graph and each
delegated permission; account type and platform are choices on Microsoft's page. The status below the form
shows which fields are missing. After saving, it shows the read result for
your own linked accounts or directs you to Inbox to connect one.

The server administration registers a confidential **web application** with the respective
provider, once for the server. Settings → “Outlook and Microsoft 365” shows every step and the exact
redirect address, `<LUMEN_ORIGIN>/api/inbox/oauth/callback/microsoft` (each server needs its own registered
HTTPS address), and takes the application (client) ID and the client secret. Both are sealed with the service
key (table `provider_apps`, `PUT`/`DELETE /api/inbox/oauth/providers/microsoft`, administration only) and
apply at once; the secret is never shown again. A secret Microsoft does not accept (`invalid_client`) is named at
the mailbox, on the sign-in's return page and on a mail that waits to be sent; no sign-in ends for it.

A server setting still works and goes first where both values are set:

* `LUMEN_INBOX_MICROSOFT_CLIENT_ID`, `LUMEN_INBOX_MICROSOFT_CLIENT_SECRET`
* `LUMEN_INBOX_MICROSOFT_TENANT`: `common` (default), `organizations`, `consumers`
  or the concrete tenant UUID. An application registered for one organization only needs this one.

The secret belongs nowhere else, never in web or mobile bundles or Git.

Microsoft needs, delegated, `openid email profile offline_access`,
`https://outlook.office.com/IMAP.AccessAsUser.All` and
`https://outlook.office.com/SMTP.Send`, for calendars `Calendars.ReadWrite`. IMAP and SMTP AUTH must be allowed for the mailbox
and the tenant. A successful OAuth login does not replace these provider permissions.
Lumen checks explicitly returned mail permissions on code exchange and
token renewal. Pure identity permissions are rejected before account confirmation;
on connection errors the OAuth path names the provider or mailbox permission instead of an app password.

The server uses code exchange with PKCE/S256, a one-time state, a signed
OIDC identity and a nonce. The process, valid for ten minutes, is bound to the original
Lumen session; a browser callback alone creates no account. Foreign
identities, other clients and tenants, repeats and duplicate account connections
are rejected. Access tokens and refreshable tokens stay encrypted with the separate
server key; renewed tokens are replaced atomically. No provider passwords are
stored with this sign-in. Mail targets are fixed to the provider servers.
Reverse proxy access logs must not record the query of the callback addresses;
the API removes it before its own access log and delivers a static page
without resources, referrer or third-party scripts.

“Sign in again” in the account settings keeps identity, signature, rules and
message references. It stays the same account: released messages that are still
waiting or scheduled keep release and time, open appointment proposals
stay open. This also applies to a new password if server, address and
user name stay the same. What no longer matched the account before must be
checked again, and a message whose time passed during an ended
sign-in does not go out after the fact. Removing deletes the
local provider tokens and stops waiting messages; the provider permission can
additionally be revoked at the provider. An IMAP or password account is not
silently converted.

Native and external calendars are described in the [Calendar contract](calendar-contract.md).
Private accounts, contacts, settings and mail references get
RLS protection. Shared calendars need an invitation and its acceptance.
Existing user content is not moved or reassigned by the new Inbox
migrations.

Sources: [Python IMAP](https://docs.python.org/3/library/imaplib.html),
[Python SMTP](https://docs.python.org/3/library/smtplib.html),
[IMAPClient](https://imapclient.readthedocs.io/),
[Microsoft OAuth for IMAP/SMTP](https://learn.microsoft.com/en-us/exchange/client-developer/legacy-protocols/how-to-authenticate-an-imap-pop-smtp-application-by-using-oauth),
[Proton Bridge](https://proton.me/support/imap-smtp-and-pop3-setup).

## Conversation histories

`GET /api/inbox/messages/{identity}/thread` connects known messages of the same permitted account through Message-ID, In-Reply-To and References according to RFC5322, never through the subject alone. Accepted and unclear own replies additionally use their existing source binding. Copies already present as provider mail are deduplicated by Message-ID. The directory contains no mail texts or Bcc addresses; each contribution is read again on opening through the canonical mail or draft access. Currently known headers are explicitly marked as `coverage=known_headers`;100 contributions limit the visible answer with `truncated`. There is no new global conversations database and no rewriting of existing mails.

`include_folders=true` on the normal message list endpoint delivers folders and the first header page from the same IMAP sign-in. The current account area keeps at most64 mail bodies/max16MiB in RAM as well as the existing limited image cache. On reopening a cached mail the source rights are checked fresh. Account change or sign-out empties the instance;401/403/404 empty content and previews. A neighbouring mail is prepared after a quiet phase without a read mark. Provider accesses stay serialised, waiting foreground actions are served before speculative fetches. This RAM cache is no offline storage.

Background sync: the existing worker processes `lumen.inbox.sync` in its own queue `inbox-sync`; the calendar sync (`lumen.calendar.sync`) runs over the same building block. A task works as long as something is due: several accounts at once, per account one portion after another (a folder directory or at most 200 headers) over a held sign-in. If a server does not answer after three seconds, it gives up its place; a faulty account or a faulty folder holds up no others. A round looks at every folder once, the inbox first; the next one starts afterwards at the set interval, but at the latest when only older mail is still being loaded or a folder permanently fails. At the same time only one request reads per mailbox; every other request (app, device, tool, task) waits its turn and gets in between two portions. No message texts, attachments or send actions. Derivable UID and folder states lie privately under RLS in `inbox_sync_state` and `inbox_sync_folders`. The setting “manual” starts only on explicit refresh. An opened client asks for the local state every five seconds instead of loading the provider mailbox again. Drafts and reading position are kept. After a permission is withdrawn, sources are discarded and your own unsaved text stays visibly locked until reconnection. Folders with over 100000 messages are explicitly marked as incomplete.

`GET /api/inbox/accounts/{id}/search`: `query`, `sender`, `recipient`, `after_date` (inclusive), `before_date` (exclusive), `status=any|unread|read`, `flagged`, optionally `folder` and an opaque `cursor`. Search is provider full text, not only the already cached holdings; at most five folders and30 headers per page, follow the next page even with initially empty hits. All source references run through the same private rights checks. The folder list is limited to200 and reports the limit.

Writing: the shared Tiptap toolbar supports formatting, lists, quotes, safe HTTP(S)/mailto links and undo and redo. Private text templates (max30, 6000 characters each) lie in the revisioned Inbox settings and are added as text at the insertion point. The existing signature per account can also be inserted there; your own existing text is not replaced in the process.

Attachments: pasting or dropping raster images into the editor creates private CID image parts; other files land as attachments. Image limits10MiB/40MP, checked PNG/JPEG/GIF/WebP; previews are short-lived blob URLs and are released on closing. Draft HTML accepts only image IDs belonging to the current draft. The SMTP stream uses multipart/related inside the HTML alternative and multipart/mixed with additional files. Removing an image attachment first removes its text reference and saves by CAS. Drive can be inserted as a file copy or as a current protected link; links change neither rights nor shares. Other file types remain downloadable attachments.

Recipients: To/Cc/Bcc use the same recipient building block with chips that can be removed one by one; unconfirmed or invalid text stays editable and is checked on the server before sending. Suggestions prioritise favourites, matching prefixes and frequent recent correspondence; exclusively private contacts and connected mail accounts. Private groups (max30 with 100 unique addresses each) are managed under Contacts and resolved into single addresses before sending. Stored in revisioned Inbox settings, without changing existing contact holdings.

Contacts (G10): mail headers from the running background sync supply private correspondence suggestions under Contacts and in address completion; no contact rows of their own are created from them. An address book paired through the Proton Bridge is synced along and also suggested.

Google contacts: in the Inbox settings the person chooses one of their service connections to Google's contact service (`https://people.googleapis.com/mcp/v1`); “Connect Google account” creates it there, signs in and chooses it
([Known services](remote-mcp.md#known-services)). On selection Lumen checks for `search_contacts` and uses it once with an empty filter. From three characters on, address completion (`GET /api/inbox/recipients/connected`) and `lumen_inbox_recipients` ask there live; the address field waits briefly for a typing pause and has at most one request open. Nothing of the contacts is stored. What daily quantity Google sets for contacts is not documented; therefore Lumen asks sparingly, and with an already complete address the address field does not ask there. If the sign-in ends, Lumen reports it once and does not ask until the new sign-in. The earlier download through the People API with its own sign-in no longer exists; holdings stored back then stay in the database but are no longer read. Microsoft and other address books are not connected.

Labels and searches (G11): personal labels are stored only on explicit action on the chosen mail (max20/100 characters each), by private source reference and revision check. Provider fetches do not overwrite them; this is no renaming of IMAP folders or provider labels. The private label view finds marked mails across known mail folders. Saved searches hang on their own connected mail account, contain validated search criteria and never a volatile result cursor. They can be removed under Inbox settings. No new tables and no rewriting of existing data are needed for this.

“Always do this …” (formerly “Create rule from email”; “Edit the blocks yourself” still opens the rule editor) takes over the actual sender, the account and a checked private reference to the original. The new template starts paused. The existing preview reads matching mails but does not change them. The new rule action “Apply label” works only on mail arriving in the future; it produces no provider write operation. The link back to the original stays part of the rule.

Reading (G12): previous and next buttons switch within the visible result list and load its next page if needed. Optionally, after archive or trash, you move to the next remaining mail (at the end to the previous one). Keyboard shortcuts start switched off and can be activated under Settings or the visible keyboard help: J/K, R/A/F, E, Del, S, /, Esc, ?. Input fields, IME composition, open dialogs and menus, modifiers, held keys and events handled elsewhere trigger no mail action. All changes run through the existing checked mail actions, including revision-bound receipts. Navigation is locked with unsaved reply text.


## Optional offline operation (G13)

“Offline” in the Inbox header prepares the public interface and activates, only after explicit consent, an encrypted local copy of this user and browser profile. Its own offline passphrase (at least12 characters), PBKDF2-SHA256600000, AES256-GCM with a fresh nonce and owner/record AAD; the key is not exportable and only in memory. Credentials and API answers are never stored in the service worker cache. It contains only the closed public asset graph of the offline entry (scope in the respective delivery record).

Calendar periods are selected separately through “Save period offline”.
Opened mail texts and selected calendar copies are valid for seven days; your own drafts stay until explicitly removed.32MiB per user displace only read copies, never drafts. Attachments and external image bytes stay online. Locking and signing out remove the key; signing out also locks other open tabs. Browsers can discard local data; an offline copy does not replace a backup. Without the passphrase there is no recovery or plaintext fallback.

`/inbox-offline.html` uses the same text editor, recipient building block and safe mail reader. Sync checks the current sign-in, account permission and exact server revision every time. It stores only a draft, never a send release. Conflicts keep the local and the server version; an explicitly created plain text copy gets a fixed, reusable ID before the first request. Formatting, reply linking and attachments stay with the original. A supported fresh browser start without network is checked; native embedded profile persistence needs its own runtime acceptance and is not derived from browser support.

## Shared Lumen tools (G14)

The public fixed skill `lumen-inbox` is distributed over the same skill discovery on server and desktop. The normal private tools cover accounts and folders, cross-folder provider search, reading sources and attachments, connected histories, actual recipient suggestions and groups, labels and organised views, private organisation as well as reply drafts with Cc/Bcc and original reference. Rule proposals arise only paused. Accounts, the choice of the contact connection, local offline copies and sending remain personal decisions in the interface. No special path for providers or topics and no second model task is used.

All tools keep current device, Inbox and conversation audience rights; private Inbox content does not get into shared project conversations. Mobile uses the same capabilities with its own explicit Inbox permission. For source and rule changes the same CAS protection applies as in the interface. Call serialisation keeps omitted optional fields, so that for example a label change does not delete an existing follow-up reminder.

Mail notices can be limited under Notices to personal and important mails. The chosen AI connection checks new mail texts and creates a short summary; advertising and newsletters stay silent. The selection must be switched on explicitly. The all-mails mode reads no mail content for this. Invalid AI results produce no unchecked mail notices.

## Checked sender (26.12.2026)

An opened mail says whether its sender is checked (`mail_sender`). Lumen fetches the original and verifies a DKIM
signature itself (RFC 6376 and 8463, keys over DNS): the signing domain is the From domain or a parent of it, From,
Subject and Date are signed, and the signature covers the whole body. An `Authentication-Results` line is never read.
Anything else is „nicht geprüft“: no fitting signature, a mail over 40 MiB, and every Google mailbox,
which hands out no original. While the DNS is silent nothing is said, and it is asked again the next time. A checked sender says which domain sent the text, not which person wrote it, and an old
genuine mail sent again stays checked. The result is kept with the mail (`inbox_message_states.sender_check`).

For acting on a mail without asking, more is needed (`whole`): every header Lumen passes on is signed, a line about
the body's parts (`Content-Type`, `Content-Transfer-Encoding`, `Content-Disposition`) stands once and names no file
unless signed, the signed To or Cc names the mailbox, and the mail is neither an automatic answer nor mail of a list. `lumen_inbox_read` says
`sender_checked`; `lumen_inbox_search` with `checked: true` and one sender returns only such mails.
