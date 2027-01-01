# Further web apps

After sign-in the web apps send the account ID with API requests, including file transfers.
The session still determines access. If another tab has switched accounts, the server rejects the
request before reading or writing on behalf of the new account and the page reloads. Signing out
stops transfers. Clients without the optional `X-Lumen-Account` header continue as before.

## Projects

A project brings together deliberately chosen materials, conversations and tasks.
It is not a global workspace selection. Content keeps its ownership
and its original access rights; a project membership does not automatically release
private sources. The current project interface uses
`/api/project-collections`; existing `/api/projects` routes remain for
compatibility. Paired devices additionally need the matching
project and source permissions. [Account and project model](account-resources.md).

The interface follows Lumen Desktop with projects → initiatives → tasks and
the detail views notes, material, task and results. Revisions,
dependencies, archive and durable tasks are described under [Projects](projects.md).
New project drafts are not shared implicitly over MCP.

## Translate

Translate text, rephrase it or only correct it. Target language and
style can be worded freely; no language-dependent word filters. `POST /api/translate`
and `lumen_server_translate` create the same durable task. Text up to
18,000 characters, idempotent submission, status, preview, copying and
result file on the web. Correction keeps the original language and style. These tasks
read no additional personal memory. Quality and languages depend
on the chosen model; real model inference was qualified separately.

In addition a typed PDF processing path is present in the source code:
`POST /api/translate/pdf` deliberately uploads a PDF, after a structured
model translation the queue produces a new PDF with a layout report.
Original and result preview and download are implemented in `web/src/compose-pdf.tsx`.
This is not a general release of layout-faithful PDF translation: real
provider multi-batches, installation, desktop limits and staging acceptance are
separate open release checks. The existing text path stays independent of this.
The PDF path needs the separately released processing storage
`LUMEN_COMPOSE_SCRATCH` and app storage; no local substitute is created.
The PDF path runs in the document core: [`lumen-document`](../rust/shared/document-core/README.md).
The Reader uses PDF.js and changes no PDF layout through reading.

## Reader

Modern Word, Excel, PowerPoint and OpenDocument files (DOCX/DOCM, XLSX/XLSM,
PPTX/PPTM, ODT/ODS/ODP) get a readable content view. Sheets and
slides stay recognisable; “Read more” opens the following section. The same
server processing serves web, desktop and mobile. Original files are kept;
the content view is not an Office editor and not a faithful page preview.

PDF selection from Files, page change, zoom, extractable page text and saved
page and text highlights. Highlights are stored separately and stay with the
immutable file ID and version; the original is not changed. Readers may
view them, editors and managers may create or remove them. Lumen reads the highlights of
a PDF in its runs (`lumen_reader_marks`), a paired program with the artifacts capability of its device.

PDF.js 6.5.438 runs on demand in the browser worker. No PDF scripting or XFA layer,
no automatically opened links or attachments, no external resource sources.
CMaps, standard fonts, colour profiles, WASM decoders and their licence texts are
delivered locally. Browser canvas is limited to 8 million pixels and 4096 pixels edge length;
PDFs up to 64 MB and 2,000 pages. Password files must for now be unlocked locally;
image scans contain no extractable text without OCR. The highlight is
a saved text excerpt or page reference, not a change in the PDF.

Sources: [PDF.js example and API](https://mozilla.github.io/pdf.js/examples/),
[pinned release](https://github.com/mozilla/pdf.js/releases/tag/v6.5.438),
[licence](https://github.com/mozilla/pdf.js/blob/master/LICENSE).
Our own code is under AGPL-3.0-only, PDF.js and bundled components keep
their original terms in `licenses/web/pdfjs-dist/`.

## Lumen System

App catalogue → choose device → start request → allow locally. As an app
only `system` can be started; no file paths, arguments or shell commands in the
protocol. No screenshot is sent to the server this way.
Lumen Companion remains a desktop app and is not offered on the server.
Existing action receipts stay readable.

Lumen System can also request status measurements of the selected desktop:
CPU, RAM, root drive and network rates. If the user has granted `system_read` and the
local system permission beforehand, the connector measures and transmits these
values in the background without an additional dialog. The permission can be revoked locally
and on the server; it allows neither process or file contents nor window images.
A status preview opened explicitly by hand has the separate
“Share snapshot” path. You still allow each app start individually.
The web view shows the time of measurement. Details: [Device diagnostics](device-diagnostics.md).
Device binding, five-minute expiry, denying, atomic takeover and revocation
use the same contract. Results stay limited to the requesting device.
Status query and permitted app start are separate operations.
Further diagnostic and
management functions with their own rights are described in
[Device diagnostics](device-diagnostics.md) and [Device management](device-management.md).

## Inbox

Private IMAP/SMTP accounts, an inbox with 30 messages per page and drafts
with an immutable send preview. Only a deliberate browser release sends; MCP
can, with its own Inbox device capability, read and propose drafts. No
automatic mails, no IMAP deletion or Seen change, no external images.
Messages up to 2 MiB, explicit attachment downloads and selectable IMAP folders
with Unicode names. CalDAV finds calendars and shows up to 90 days and 500 occurrences.
New appointments and changes to single appointments are checked before the conditional save;
series and invitations remain editable in the original calendar.
See [Calendar contract](calendar-contract.md).
Details and the Proton Bridge limit: [Inbox contract](inbox.md).

## Meeting & Radio

A shared entry with two tabs: upload recordings and play them deliberately,
transcribe on the server, summarise chosen texts or notes or turn them
into a listening script. Local CPU recognition uses whisper.cpp 1.9.4 and
the separately installable, hash-checked Whisper small model (190 MB).
A recording has no length or size of its own: disk space and the account's quota bound it. The server
reads the recording itself and converts WAV, MP3, OGG, FLAC, WebM and MP4 with FFmpeg to mono 16 kHz if
needed, in the same limited offline process without network access; no copy is created in Drive. It is
recognized in pieces of at most five minutes, cut at quiet places. The task shows how far it is
(“… · 10 of 60 minutes”), keeps what it has heard for a restart of the server, and after a piece lets
another waiting recording have its turn. The browser sends a recording over 64 MiB in parts; through the
desktop and mobile apps an upload takes at most 128 MB. The browser's own recorder still stops at 15
minutes. A record (the text field of the Audio Studio) holds up to 200,000 characters, turning a text into
speech takes up to 18,000; the order for a summary adds no limit of its own. Another try after a failure or a stop goes on behind what was heard. With the optional voices model
(WeSpeaker ResNet34-LM, CC BY 4.0, 27 MB, through the same setup) each passage with several speakers
states who is speaking; names apply only within the recording, voice vectors are not stored. The normal tasks offer cancellation,
result files, quotas and the access rights of the sources used.
MCP needs the matching task and artifact rights.

Real recognition and actual model answers for summary and listening script
were checked. Browser recording with level meter, stop and discard and explicitly permitted upload
exists. Optional local WAV voice-over and the voice dialogue in the shared search field exist; for that, recognition and voice models must be set up.
See [Media contract](media-contract.md).

## Bookmarks

The person's own start page: bookmarks with an address (HTTP or HTTPS, without user name and password), name, group and
at most one sentence with its time. Search on the page (key `/`, Enter opens the first
hit), trash with restoring and permanent deletion (`POST /api/trash/bookmarks`: first the exact list,
then the same ids with its signature; only the person, not Lumen's tool). Bookmarks belong only to the person; there is no sharing.

Asking Lumen: the line beside the search, “Lumen: Why?” on a bookmark that does not answer, “Set up my
start page” on the empty page and “Ask Lumen about this” in the details start an ordinary conversation
(`POST /api/tasks` like the input there). No run kind of its own, no tool list of its own.

Measurements: a bookmark can name a system from Infrastructure (form or `system` of the tool). The page
then reads its existing measurements through `GET /api/infrastructure` with the person's rights and shows on
the bookmark at most three, those above their threshold first. The page measures nothing itself. If the system
is removed, the bookmark stays.

An address is asked only while the page is open (when opening, after saving, on returning
to the browser tab) or when Lumen reads the bookmarks; no timer, no history. It is one `GET` without
sign-in; a certificate is not checked, a redirect is followed only on the same host.

A bookmark's logo comes from the service itself, never from third-party logo services: if a bookmark has none yet,
the same check asks for the images that the page names as icons (`apple-touch-icon`, `icon`; first
a vector image, then the largest, at most three), otherwise for `/favicon.ico`. Only the same host, without sign-in and
cookies, by the same rules as the check, together at most 4 further seconds. Kept are PNG, JPEG,
GIF, WebP, ICO or SVG up to 512 KiB, if the answer declares itself an image and the content is one. A new
address discards the logo; if fetching fails, the initial letter stays and the next check tries
again. It is delivered only to the signed-in person (`GET /api/bookmarks/{id}/logo`, `nosniff`, locked
CSP) and in the page only as `<img>`.

Whom the server asks: for the administration account, every entered address, also in the home network. For all other
accounts only if scheme, host and port are a service target released by the server administration (including
`LUMEN_SERVICE_ORIGINS`), as for their service accesses. Of the result remain “answers” or “does not answer”
(no answer in 4 seconds, 502 to 504), the title of the page and the time. “Not checked” means the
server does not ask there: no released target, itself, link-local or a name it cannot resolve. The
release applies only to this request, not to service accesses, web search or computers.

Lumen uses `lumen_bookmarks_read` and `lumen_bookmarks_save` in every run according to the person's rights. In
routines and on waking it writes only sentences on existing bookmarks; subtasks save nothing.

## Chat & Meet

People on the same server write to each other, in the browser, on the paired iPhone and in Lumen Desktop (device right
`chat`; there, with a current app, meetings too): one-to-one chats (exactly one per pair) and groups with a name
and one of four icons. Text up to 8000 characters, reply with quote, emoji reactions, pinned chats,
the line “New from here”, unread counters. Ticks: “sent” (the server has the message), “delivered” (an open Lumen of every person who
could see it has loaded the chat list) and “read” (everyone had the chat open). Meetings exist where
a meeting service runs (below). Lumen reads a person's chats at their request (“@Lumen”) and
writes there only once they permit exactly this text; a device's chat window may permit or reject exactly this step.
On request Lumen also prepares a new group (`lumen_chat_write` with `group`: name, people, optionally a first
message). The card names the group, the people and the message and binds the account ids; accounts whose names can be read
as one another ("Dora", "Dora Weber") are told apart by the chats the person shares with them, never by a mail address. The group is made only when they permit it,
by the function that also makes a group by hand (`chat::group`), and its first message is marked as written by Lumen;
if one of the people has no active account any more, nothing is made and the card says who. Lumen adds no account to a
group that exists (`tests/test_chat_new_group.py`).
If a device lacks the right `tasks`, a message with “@Lumen” still goes out, and the
page says which right is missing and where to give it; a question with “Only me” on the desktop continues, as everywhere, the person's own
conversation. The chat window of Lumen Desktop has, for this and for everything further (“Make something from this”, next
appointment, “Open conversation”), the rights they gave the device, like the iPhone; what the device lacks stays
closed there. If the device holds the right `tasks`, the chat window also shows the card “Change by Lumen”
under the message of the run, with Allow, Not now and Take back (on the desktop with the person's key,
`docs/acts.md`); without the right it only says that something is waiting for their permission. If the question is in the chat, their run also reaches no connected services
(remote MCP, Vault, programs of the computer) of the person; with “Only me” they remain. Question and answer of such a run are read along with the chat only by someone who may also read their conversations
(device right `tasks`).

A question in the chat may set a wake (“ask again on Friday”): only on a time or on something in that chat, not on
anything of the person. The turn it starts stands under the same question with the same limits as the question, and what
it sends answers it there, in its thread in a group, again only with their Allow. It returns there only if every turn of
that conversation stood in the chat; after a turn “Only me” it stays theirs. If they have left the chat or withdrawn the
question, or a guest reads along by now, it stays with the task and says why. With a guest in the chat no wake can be set
(`tests/test_chat_jobs.py`).

A run that works for a chat (of a routine or of a wake on `chat.message` or `meeting.ended`) stands in that chat’s
“Only me” of the person (`chat::job`): its card with Allow, its result and, while something waits for them, a dot on
the Lumen button; its notification leads there. Nobody else in the chat sees any of it. Their next question there
continues their own conversation even if the history is still loading. They can answer the job with “Reply”, offered where nothing followed
it. A run that came on its own into a conversation they did not begin there with their own “Only me” question stays a
job, also after they answered it once: it never holds the input, and a question continues at the end of that
conversation once that is done (while it still works, a new conversation begins). Standing there gives the run
nothing: what was closed to Lumen in that chat stays closed to it until they ask from there themselves
(`chat::asked_here`, `tests/test_chat_jobs.py`, `web/tests/chat-job.browser.js`). After they leave the chat, the
notification leads to the task again. An image opens large in the chat, with “Save” and “Close” (the image view of
Photos, `web/tests/chat-stage1.browser.js`), and steps through the other pictures of the messages the chat has loaded,
in their order, by arrow keys, buttons or a swipe (`web/tests/chat-pictures.browser.js`); taken-back messages and Drive
pictures the person may not see are not among them.

In a group, the menu of a message has “Reply” and “Reply in thread” side by side. “Reply”
quotes the message in the chat. “Reply in thread” opens its thread with the input active: the first message and
all replies to it, including replies to replies. In the chat there is one line per thread at the newest reply (beginning
of the first message, who wrote what last, number of replies, “new” and, on a mention, “@”), and under
the first message the number. A tap opens the thread at that place in the chat, with the same input, at its first
unread answer (with its own “New from here” line), else at its end; “Back”
leads to the place in the chat. What is written there, also a question to Lumen, belongs to the thread and is visible to everyone in
the group; “Reply” quotes there within the same thread. Whoever quotes the first message of a thread in the chat
writes into the chat. Search, pinned items, “Shared” and the address of a message open its thread at it.
Lumen reads a thread with `lumen_chat_read` (chat and number) and answers in it if the question is there; with
`in_thread` it chooses in `lumen_chat_write`, like a person, between thread and chat, and what they permit names the target.
One-to-one chats and the guest page have no threads; there it stays with the quote. Unread counts per chat as before. Whether a
message belongs in the thread is said by the sender (`in_thread` when sending); the database sets the number when
saving (migration 445), earlier replies stay where they are (`tests/test_chat_threads.py`,
`web/tests/chat-threads.browser.js`).

A chat with more unread messages than one portion opens at “New from here”. Whoever reads to the end of what is
loaded gets the next messages by themselves, below, without the page moving, and only what was on the screen counts as
read; this works the same after a jump to an old message. “Load newer messages” stays for the keyboard and for a read
that failed. Older messages still come with “Load older messages” (`web/tests/chat-far-unread.browser.js`).

A message of your own stands in the chat immediately when sent, with a clock (“sending”), afterwards with ticks. If the server does not
accept it, “Send again” and “Discard” stand under it; sending again stores nothing twice (`client_key`). The
own messages of a chat go one after another in the order written: one that did not go out holds back those
written after it until it is sent again or discarded; every waiting one can be discarded. Another
account in the same tab sees nothing of this and does not wait for it. The page shows new items as soon as the event stream
reports them (migration 287). Measuring speed, only with test accounts: `scripts/check_chat_speed.cjs`.
Before a delivery it runs short with `LUMEN_GATE=1` and says for each goal “met”, “MISSED” or “not measured”; its
head comment lists what it needs. A “MISSED” counts only when the machine does nothing else: under load every time
grows, while old against new in turn (`old=url,new=url`) still compares. Meetings, push notices to a locked phone and
everything that needs real devices are not measured by it.
A file from the device has no goal beyond what the line itself takes: with the upload slowed (`LUMEN_NET`) the run
prints its time beside that, without a verdict.

A file that is still being uploaded to Drive shows a bar and percentage in its bubble and “Cancel” under it. That
takes the message away, lets Drive discard the part already arrived (`DELETE /api/drive/uploads/{id}`, the
remembered key for resuming goes with it), sends nothing and lets what was written afterwards go out at once. Once the
file is fully there, only “Take back” remains on the sent message. If Drive is still writing the held part
(answer 409), Lumen asks again up to six times at intervals of 0.3 s; without an answer from the server the part stays
where it is and the same file continues there. If “Cancel” is pressed at the moment Drive is already
completing the file, it stays in Drive and nothing is sent (`web/src/drive-upload.ts`, probe
`web/tests/chat-upload.browser.js`).

A question to Lumen for yourself alone with a file from the device shows the same bar, percentage and “Cancel” in
Lumen’s column while the file is on its way. “Cancel” takes that file out of the question; your words and the other
attachments stay together in the column, where you can ask again or discard them, and nothing is asked until you do.
“Change” is offered once no file from the device is left to upload (`web/tests/chat-lumen-unasked.browser.js`).

Without a connection nothing is rejected: the message waits with a clock (“Waiting for the connection; it then goes by
itself.”), can be changed and discarded for that long and goes out by itself, with the same `client_key`, so at most
once. What is not yet on the server the browser keeps on this device, file and voice message too
(IndexedDB): after a reload or a closed tab it goes out as soon as Lumen is open in the browser again, no matter in
which app. A second tab takes nothing away from an open one; what a closed tab left behind, a still
open one takes over only the next time a chat is opened. By itself only what was written under the same sign-in goes out:
if the sign-in expires, after signing in again it is there with “Not sent.” and “Send again”.
“Sign out” deletes this account's outbox and drafts on the device (`web/src/chat-outbox.ts`, probes
`web/tests/chat-outbox.test.ts` and `web/tests/chat-account.browser.js`). Without a connection the browser can show the stored chat list and the
local copies of the messages. Once a chat is in the list, Send and Enter work even while its history
is loading. New messages wait behind the restored outbox. Only a valid message number or task ID
confirms delivery. For a correction the server must also confirm the new words, either in the receipt
or in the history under the same key. The outbox shows the message until the chat shows it in its place. A private question
waits only in Lumen’s column. The list alone never marks messages as read, apart from “Completed” under “What needs me?”.
For missing images, files and further messages the browser needs the connection.

Before sending, text, links and reply reference stay per account and chat on the device. Chosen files,
videos too, and voice messages are back under the input field after a chat change or reload.
“Remove” takes away the respective attachment. Only “Send” hands it to the outbox. With a running
voice recording the browser restores the already saved audio blocks after the reload.
The microphone stays off. The last part not yet saved may be missing.

The browser places the files in IndexedDB. After seven days it tidies them up the next time Lumen is opened.
The period also bridges a long weekend. Up to 64 MiB per selection leave room for several minutes of audio
or a short video and limit the storage needed for large attachments. With larger selections or if
IndexedDB is missing or full, sending from the open view remains possible. Recovery after
a reload is then not assured (`web/tests/chat-upload.browser.js`).

“From Lumen” attaches links to a message (at most ten, also without text; migration 284, `chat_links.rs`):
files and folders from Drive, notes, projects and their tasks, Inbox tasks and appointments from Lumen calendars.
Appointments of connected external calendars are not stored by Lumen and therefore cannot be linked. Only kind and identifier are stored
(and whether the thing may be read in the chat, see below): the thing stays in its app, the
link gives nobody a right in that app, and every person gets the card with their own rights. Whoever
may not read the thing either there or in the chat (or it no longer exists) gets from the server neither title nor kind nor
identifier, only “Content you may not see”. You can attach only what you see yourself, and
only to your own message. Inbox tasks belong only to their person; in their app others always see the locked card. Search:
`GET /api/chats/things?query=`. A window of Lumen Desktop shows only its app: there the cards are links that the
desktop app opens in the browser; a locked one (the computer lacks the right) leads to the message in the browser.

The way back is called “In Chat & Meet” everywhere (Drive: file and folder, Notes, Projects and project task, Inbox:
task and appointment): the messages and groups that point to the thing, also a file that was sent from the device,
and “Share in chat” (if there is no chat yet, “New chat” leads there and takes the thing along). It shows only what the person may read in their own chats, and only for a thing
they may see (`GET /api/chats/linked?kind=&id=`). For a note, folder and project it stands above the content and is
there an expandable line with the number of places. In Lumen Desktop and on the phone it is missing, because there is
no chat there.

**What I send into the chat can be read there** (migration 435). Readable are single things: a file (also a photo)
from Drive, a note, a project and
Inbox task, an appointment, a mail, a conversation with Lumen, a recording, a bookmark, an entry from Devices & contracts and an entry from
Code & Automation. Before something of this becomes readable (under the attachment before sending, in the forwarding dialog, beside
“Let them read it here”) and afterwards under the message stands the same sentence: “Everyone in the chat and their Lumen can read it,
including later changes.”; for a conversation “…: the questions asked before sending, not later ones.”, both when mixed; if the
chat has guests, additionally “Guests do not see it.” (when forwarding, at the chat in the list).
Only a link under which this sentence stood is readable (`read` per link when
sending; `chat_links.readable`, only on own `shared` rows). Own means: you manage it yourself (a note,
project task and entry from Devices & contracts also as administrator of the project, an appointment only as owner of its
calendar; a file only from your own Drive, not from a project and not one you only get
to read), and it is not in the trash or archive. Collections (folder, project, calendar) you share as before
where they live; Infrastructure has its own sharing, nobody reads memory and vault this way.

A file is read like an attachment: an image is in the message, everything else is downloaded
(`GET /api/chats/{chat}/messages/{id}/things/file/{kennung}/content`, the same path as for the attachment: `?preview=1`,
partial requests, no caching, checked again on every request and during transfer). Delivered is the
current version. A photo in the locked folder is encrypted and cannot be attached at all; if one is later
moved there, reading ends.

**The attachment itself** (a file or an image from the device, forwarded ones too) is there for the people in the chat anyway.
Lumen reads it there if it was sent with the sentence “Everyone in the chat and their Lumen can read it.”
(`chat_messages.file.read`) or the person later chooses “Let Lumen read it” in the menu of their message; “Stop letting Lumen
read it” ends that (`POST` and `DELETE …/messages/{id}/access` with `{"kind":"attachment","id":…}`). What is read is
exactly the version sent, not a later one from Drive, with the same checks as for the links (`item` 11,
after their ten places). Older attachments are closed. A file that Lumen itself sends also goes out closed
(its question for permission says nothing about reading); the person in whose name it came can release it in the menu.
Voice messages stay outside. Guests get attachments as before, and before sending it then also says “Guests see
attached files.”. A question to @Lumen asked openly in the chat reads none of it while guests read along; with “Only
me” it reads it, as with the links, because only the asking person sees the answer.

The view shows exactly this one thing (one kind = one arm in `chat_links::reading`): for tasks and appointments the
fields and the note text (an appointment without its calendar and without reminder); for a mail From, To, date, subject
and the plain text, without attachments, HTML and external images, fetched from the person's mailbox on opening and not
marked as read there; for a conversation questions, interjections and answers without the line “Asked in the chat …”; for a
recording the text without audio; for Code & Automation description and instruction, never sources, results or permissions.
It does not show images and attachments of the thing. What is read is the
current state, read only. A conversation is read only up to the time of sending (`chat_links.created`):
rounds that began afterwards, and interjections from afterwards, are not part of it, not even as a title; the answer of a
round running at the time of sending is part of it. Forwarding and “Let them read it here” show the state of the
original message, and the person themselves sees their conversation in full in Lumen. The card opens a view beside the chat (phone: a sheet over the chat,
`web/src/chat-read.tsx`, `GET /api/chats/{chat}/messages/{id}/things/{kind}/{kennung}`). The server checks anew on every
read: member, the message visible to this person (since they joined) and not taken back, the link
readable, whoever sent it still in the chat (since before this message) and the thing still theirs. Whoever reads along as a guest
gets neither content nor title. No right arises in the thing's app: no search, no changing, no linking or
passing on. “Stop letting them read it” under your own message (or in the block “In Chat & Meet” at the thing) ends
it (`DELETE …/messages/{id}/access`). Older messages and links without the sentence stay locked until the person
chooses “Let them read it here” under them (`POST …/messages/{id}/access`). That works the same in the browser, on the phone and in Lumen
Desktop; ending works with the right “Chat & Meet” alone.

**Writing a note together** (`rust/src/chat_note.rs`, `chat_links.writable`): under the sentence, a note of one's own
(not a project's) has the tick “Write together”, off until the sender sets it, for this message alone; on the sent
message it is switched on and off apart from reading (off ends it for that note in the whole chat, as ending reading
does). Writing includes reading. Whoever sees the message and is no
guest then changes and deletes the note's **text** with the sender's right, asked anew at every save and live update
(message still there, flag set, sender still in the chat and still the only owner, writer a member who sees the
message), also where the note is closed to Lumen. Title, collection, tags, the approval for Lumen, deleting the note
and its earlier versions stay with the owner; forwarding the card carries reading only. The card opens the Notes
editor beside the chat (phone: the whole page). Saves go through the same `note_merge` path as in Notes; what somebody
else wrote counts as foreign content for the note from then on, and the version keeps who wrote it. `GET …/note/{id}/live`
is an event stream without a table: a new revision, who else has it open, and “ended” at once when the right is gone.
Lumen, asked in that chat, does it with the asking person's right: `lumen_chat_read` names such a note,
`lumen_notes_read` and `lumen_notes_propose_edit` open it (also one closed to Lumen; no rule of the owner's collections
applies to others). The change is a card only the asking person sees and allows (in the chat under “Open
conversation”); it is never applied by itself, and
the owner's earlier versions are the way back, not a button at the card. The version and the paragraph say “Lumen for Anna”.

“Shared” in the info of a chat is the list of its messages with a file or link, newest first, 30
messages per portion, each entry with a jump to the message (`GET /api/chats/{chat}/shared?before=<seq>`, right “Chat
& Meet”). A picture opens large first: the viewer steps through the pictures of the entries read so far, in the
list's order, and “Show in chat” leads to the message of the one shown. Every entry is the same card as on the message: what you may not see or what has ended stands as a
locked card without title. Taken-back messages are missing, whoever joined later does not see older ones, guests do not have the
list. Voice messages are not in it. On a phone the info makes way for the message you jump to; “Back to “Shared””
above the input and the phone’s “Back” lead into the list again, at the same place, with what had been read
(`web/tests/chat-read.browser.js`).

@Lumen reads the same in this chat with `lumen_chat_read` (`number` of the message and `item`, as they appear under `readable`
on the message). Of a file it gets the text that the document reader finds (of an image the words
on it, not the image), as with Drive in parts: one part per call, continue with `offset` = `next_offset` to the end.
Where nothing was read, the answer says that only name, kind and size are known. Even a note locked for Lumen
that someone lets be read there, it reads in exactly this chat; in every other run the lock remains. The fields
are under `fields`. If someone reads along who may not see them (guest, someone who joined later), Lumen gets
nothing for this answer. The content counts as foreign like every chat message.
What a run has read this way is a source of its receipt: another run of the same person reads it later only
if it may also read it fresh now; after ending, nobody any more. A conversation with Lumen that has read such a thing
does not go on afterwards.

Only whoever sent a link reads under it who in the chat can see the thing neither in its app nor in the chat
(checked per member with their own rights, as with the notifications; people who only joined later do not
count). For your own folder, “Let them read it” gives exactly these people an
ordinary read share in Drive; it can be taken back there. That works in the browser and on the phone with the
device right for own Drive shares (`drive_sharing`), never in Lumen Desktop. Everything else you release in its app,
where it can do that.
From three such links in one message these lines stand behind one that can be expanded.
Whoever manages a group links it in the group info to a project they see
(`PUT /api/chats/{chat}/project`). This gives nobody a right on the project; whoever may not see it sees the
locked card.

“Make something from this” in the menu of a message creates something by the apps' ordinary paths: a task (in the
group's project if the person may write there, otherwise as their own Inbox task), an appointment in their own or
an editable Lumen calendar, a note, or it takes an attachment of the message into the project as material. The
message remembers what was made from it: note and project task in the same step as the creation
(`from_message`), otherwise afterwards with `POST /api/chats/{chat}/messages/{id}/made`; whoever may not see the thing reads
only “Something was made from this”. What is made from another's message does not count as own
content on your own computer: without a watcher nothing runs there afterwards without permission. Chat has no tasks or appointments of its own; a scheduled
meeting is an appointment in the calendar (see Meetings), every other appointment gets no meeting link yet.

“Forward” in the menu of a message puts it as a new message of the forwarding person into another of their chats
(migration 310, `POST /api/chats/{chat}/messages/{id}/forward` with `to` and `key`; also into the same chat). Reading uses the
membership in the source chat, writing that in the target chat: there is no new right. The server copies the text, never the
page. Above it stands “Forwarded from <person> in “<chat>”” (the chat only for a group that the reading person themselves has in
their list; own words “from you”, words written by Lumen “from Lumen”); if a forwarded message is forwarded,
the first origin stays. An attachment becomes a file of its own in the forwarding person's Drive (at the top of Drive, with
a name suffix if the name already exists there) and opens in the target chat with their rights, not with those of the person from
whom the file came. Links (“From Lumen”) go along as far as the forwarding person sees them themselves; every reading person
sees them with their own rights. What they could “read only here” stays behind, and the dialog names it before
sending. What belongs to the forwarding person themselves,
the readers of the target chat can also read there, if the dialog showed the sentence about it (`read`). Names in the text (“@Name”) receive no notification, a chat with a Lumen run does not
arise, and a forwarded message cannot be changed, only taken back. A message from which something is made
counts as foreign content if the words are forwarded (`lumen_chat_taken`, migration 310). A message goes to
one chat: nobody outside the target chat is touched.

Your own message can be changed and taken back with no time limit (migration 288,
`PATCH` and `DELETE /api/chats/{chat}/messages/{id}`). “Change” in the menu of the message (or the up arrow key in the
empty field) brings the text into the input field; everyone afterwards sees “edited”, there are no older versions. While
changing, nothing can be attached. If saving fails, the old text is back and the new one returns to the
field as soon as nothing else is there. A
voice message has no text to change. A message that did not go out or waits behind one you change directly
on the bubble; it goes with the same `client_key`, so it stays at one even if the first attempt had
arrived after all.
“Take back” asks for confirmation and leaves for everyone only “Message taken back” in its place: text, quote,
reactions, mentions, attachment and links sent along are removed from the chat, also from the chat list and from the
quotes in replies. A file sent along stays in the sending person's Drive but can no longer be opened
through the chat. What was made from the message stays, together with the way back “In Chat & Meet”, and still counts as made from it,
and a read share given in Drive remains. What has already been read, copied or downloaded is not brought back by this. Whoever has
left a group can no longer change or take back anything there, not the earlier things even after joining again.

In groups “@Name” names a person: while typing “@” the list of members stands above the field (arrow keys,
Enter or Tab, Escape; tap). Whether someone is named the server reads from the text; what counts is the whole name of a
member who can read the message. The named person gets a notification of their own (who, which group, without
the wording), even with the group muted, and sees an “@” in the chat list. There is no “@alle”.

“Pin” in the menu of a message puts it for everyone in the chat into the line “Pinned” above the history (migration
290, `POST /api/chats/{chat}/messages/{id}/pin` with `on`). Whoever is in the chat pins and unpins, also what others
have pinned. The line shows the most recently pinned; expanded, all are there, and tapping leads to the
message, even far back. A taken-back message loses its place. Whoever joins later does not see
pinned items from the time before they joined. Guests see the pinned messages they can read themselves (migration
475), on their page and in the preview of a member; they pin and unpin nothing.

“typing …”: under the name of the open chat stands “Anna is typing …” (two: “Anna and Ben are typing …”, three and
more: “3 people are typing …”; in a one-to-one chat “typing …”) as long as someone is writing. The page reports it, with text in the
input field, at most every three seconds (`POST /api/chats/{chat}/typing`) and hears it through a stream of its own per
open chat (`GET /api/chats/{chat}/typing`, only while the page is visible); after six seconds without a report or
with the person's next message it disappears. Nothing of this is stored: no table, no event, no
waking of other streams; the report goes in the server process to the open views of this chat (one replica, more
would need PostgreSQL notifications). Whoever is not in the chat can neither report nor listen; a stream checks every
ten seconds whether its person is still in the chat, and ends with `revoked`. There is no switch to turn it off.

A file or image from the device and voice messages (recording up to five minutes) are placed by the existing Drive
upload into the sending person's own Drive; only a file of your own can be sent. A voice message goes as AAC in MP4,
which every device of a chat plays, where the browser can record that (asked for at 32 kbit/s, about a quarter of a
megabyte per minute where the encoder follows). Elsewhere (Firefox, Chromium on Linux) and for a recording recovered
after a reload or a crash it goes as WAV, about 1.9 MB per minute; while recording, the sound is kept on the device as
WAV pieces either way.

Where the server's speech recognition is set up, every new voice message is also written down
(`rust/src/chat_said.rs`, migration 461): in the background, one after the other, in the same line as dictation and the
transcript of a meeting and behind what waits there. The words stand under the player, long ones folded. A recording
longer than 30 s is recognized in pieces cut at quiet places, so a dictation or a meeting gets in between. Whoever may
hear the message reads them, guests too, and nobody else: taken back, in the trash or deleted, and the words are gone
with the sound; forwarded, they go along, also when it was passed on before they were written. An older message, or one sent before recognition was set up, offers “As text”
(`POST /api/chats/{chat}/messages/{id}/text`) to everyone who reads it. Silence says that no speech was detected; a
failure says so and offers to try again. What waits is kept with the message and written after a restart. The search
finds these words (`lumen_chat_find`), and the chat list, quotes, pins and threads show the first of them instead of the
length of the recording; all read them through `lumen_chat_words`. So does
Lumen: reading and searching a chat (`lumen_chat_read`), a voice message comes with its words like a written one, its
`voice_seconds` beside them, and `transcript` says whether they are still being written or failed. The cards she allows
(answer, thread, mark, guest) quote them too. The recording itself is never lent to Lumen as a file. A routine that waits for
words in a chat (`chat.message`) starts once the words of a new voice message are written; one without words started when
it was sent.

Until sending, what was chosen waits locally in the draft of the respective chat. Whoever may read the
message reads exactly this version (`GET /api/chats/{chat}/messages/{id}/file`) as long as it is not in the
trash; it does not appear in the others' Drive, and a removed person loses access.

For each new message a notification arises for every other member who has not muted the chat (one
per chat, the newer replaces it): name and group, never the wording. Whoever is named in a group gets
instead a separate notification that leads to the mention. Reading settles each notification when nothing
it covers remains unread. Leaving, editing and withdrawing can also clear it. Viewing the chat settles
a mention added to words already read. Writing in a chat or thread, replying from a notification and sending
through Lumen advance the read mark only when no unread message from someone else would be skipped.
Writing alone never settles notifications. Except with “Completed” under “What needs me?”, what was never on the
screen stays unread: what a jump, a dragged scroll bar or a very wide swipe skipped, gaps above the page and unread
replies hidden behind a thread preview (open the thread to see them). What ran through the screen counts as read, however fast it was scrolled; there is
no minimum time. Where more arrives at once than the screen holds, whoever stood at the end is taken along only
so far that the first unseen message stays in view. The browser reports an individual Lumen answer when it comes into view.
Fetching a chat in the background does not clear the notification. Own messages, withdrawals and
system notes never count as unread. A private question to Lumen does not read the chat.
To the iPhone, into the
browser and to the desktop it goes according to your own choice under “Chat and other notifications” and with quiet time.
Without a choice of your own every message goes out promptly, from a group as from a chat of two, also a reply in
a thread. A group is made quiet with “Mute”: it then only speaks up when someone names the person with
“@Name” (`tests/test_chat_notices.py`).

Tapping the notification about new messages opens the chat at “New from here” when unread messages stand before the
newest one (`origin.new`, `message=new`); a mention and a notification about a Lumen answer lead to their message.

**Left unread.** “Mark as unread” in the menu of a message and in the info of a chat keeps a chat for later
(`POST /api/chats/{chat}/read` with `{"unread": true}`, migration 489, `chat_members.left_unread`). With nothing new in
it the chat counts as one in the person's list and at “Chat & Meet”, also on older apps; muted and archived chats count
for no badge as before. It is a switch of her own: the read mark and with it everybody's ticks stay, nobody else learns
of it, no notification arises, it is not listed under “What needs me?”, and Lumen reads no new message in it. It goes
when she opens the chat again, writes there or says “Mark as read” (`{"unread": false}`, or a read `{"seq": …}` as older
apps send it on opening); a browser that has the chat open sends `"stays": true` with its reads and leaves it standing.

**Archive.** “Archive” in the info of a chat takes it out of one person's list, like “Mute” a switch of their own
(`POST /api/chats/{chat}/archive`, migration 474): nothing is deleted and nobody else notices. Archived chats stand
behind “Archived” at the end of the list, count for no badge (archiving settles the chat's notifications, unread messages
or not), are still found by the search and open from links and notifications. A new message brings the chat back; a muted
one only when the message names the person. A changed message brings it back when it names them for the first time.

Every active account sees name and identifier of the other active accounts, no mail address (`GET /api/chats/people`).

Membership is the only right (row-level security, migrations 282 and 283): a member reads the chat and what has been written since they
joined; a quote from before stays empty. Whoever is removed or leaves sees nothing any more. Whoever is added again (or
comes back after leaving) reads what they had read until then, and what has been written since they are back; what was
written in between stays hidden everywhere: history, search, quotes, threads, files, meeting transcripts, Lumen in the
chat, notifications and bridges (migration 473; `lumen_chat_spans` decides). An older message that was changed while
they were away stays hidden from them as a whole, since there are no older versions. What was put on an older message
in between is not theirs either: reactions, pins, marks, records of what was made from it, and letting a thing sent
with it be read (the sender ends that and lets it be read again for them to have it). A question asked openly in the chat
is answered from what everyone there can read (`lumen_chat_common`). Removals before that migration are not
remembered. Old shares of the person who was away stay ended, and they can attach a new one. Whoever manages a group changes name and picture, brings in and removes
people and appoints further administrators. If the last one leaves, the oldest member with an active account takes over. Everyone
may write and leave. Changes to the group stand as a line in the history.

Open pages learn of changes through the account's event stream (`chat.changed`, only the chat identifier) and
then read anew; additionally every 15 seconds. Paired devices with the right “Chat & Meet” use the same
addresses and hear the changes on their own event stream. There is no end-to-end encryption and no moderation: only whoever wrote the
message can change and take it back.

### Meetings

The Docker installation brings the service for this with it (`lumen-meet`, LiveKit; the update service starts it,
[connections and limits](../deploy/container/README.md#meetings)). Otherwise, and instead of it, a self-run
LiveKit server applies (`LUMEN_LIVEKIT_URL`, `_API`, `_KEY`, `_SECRET`, see `rust/src/livekit.rs`); without either,
Lumen shows nothing of this. Audio, video and shared screen run through LiveKit
unchanged, without its cloud and without its agents; Lumen writes the access tokens, calls the room service and
verifies LiveKit's reports. The addresses accept browsers and paired devices with the right “Chat & Meet”.

A meeting belongs to a chat (migration 293, `chat_meetings.rs`): “Start meeting” opens the lobby,
it arises only on joining, one per chat at a time (in a chat of two the button is “Call”, without a lobby, see below); “Schedule” creates one for a time, cancelling means ending.
While a meeting of the chat is on, starting leads into it and rings nobody again (`chat_meetings::running`): one begun at
once and not ended, or a scheduled one whose time has come and lasts (30 minutes), or longer while LiveKit names
somebody in its room. The page then offers only “Join”; before that time and afterwards “Start meeting” begins its own.
The others get a notification, unless they have muted the chat. Every member may join.
Whoever invited or manages the group ends it for everyone, renews the guest link, mutes and removes.
During the meeting the group's chat is its side view. It ends through “End for everyone”; one started at once
also through LiveKit's report that the room is empty, a scheduled one that way only if its time is reached
and something was transcribed. Otherwise it drops off one day after the start or the scheduled time.

**When its time comes** (`chat_meetings.rs`, a step of the worker's clock; migration 487, `chat_meetings.begun`). Everyone
in the chat with an account gets one notification, also who scheduled it, without switching anything on: “The meeting in
“…” has started”, in a one-to-one conversation “Your meeting with … has started”; a title of the meeting is the text below
it. It takes the place of the invitation and goes to the phone at once; it does not ring, and quiet hours and “Quiet
until” hold as usual. Who is a member and has not muted the chat is decided at that moment, so a move, a cancellation,
muting, leaving and joining later need nothing of their own; guests get none. Left out is who is in the room already
(where LiveKit answers within two seconds) and whom the calendar's reminder of this time calls: the one a minute
before, delivered to the phone at once or after their quiet time. It does not count while “Quiet until” still holds it
back and this notification would reach the phone because the chat gets through. Any other reminder of this time (kept in Lumen, sent in a digest, set
earlier) is marked done when this notification takes its place, so nobody is told twice and one card stays open. A
server that was off says it while the appointment still lasts (30 minutes), after that no more. Who said they are not
coming is left out, and who scheduled it too once all the others said so, unless a guest is in the chat or someone
else is in the room already (below). Meetings whose time had
passed before the update are not called together. The card in the chat shows “has started” with “Join” as its main
button, on an open page by itself at the time.

**Who is coming** (`chat_meetings::answer`, migration 490, `meeting_answers`, `POST /api/meetings/{meeting}/answer`).
Until a scheduled meeting begins, every member of the chat answers on its card with “I’m coming” or “I’m not coming”, and
may change that; the card shows everyone “Coming · Not coming · No answer” with the names (members with an active
account). Who scheduled it counts as coming and has no buttons. Only “not coming” tells anyone, and only them: one
notification under the meeting’s key that names the latest person who said so, renewed by a new no and taken back or
rewritten when that person comes after all; it follows their delivery choice, quiet hours and muting, and the hint on a
locked screen names nobody. “I’m coming” tells nobody. “Not coming” puts this person’s appointment of the
meeting into the calendar’s trash, “I’m coming” makes sure it stands at the meeting’s time, also for someone who joined
the chat later; an appointment that stands stays as it is. A calendar that cannot follow leaves the answer in place, and
the card says so. The page sends back the time it showed, so an answer to a moved meeting is refused. Moving the meeting
opens every answer again and gives back the appointment to whoever had said no; leaving the chat takes the answer along.
Before the reminder minute, every way to the meeting (notification, “Open meeting” in the calendar) ends at its card in
the chat, from then on at the lobby. Guests see and answer nothing. Lumen reads the answers with `lumen_chat_read`
(`meetings`; not where a guest reads along) and answers with `lumen_chat_write` (`meeting` with `id` and `coming`), each
time only after the person allowed the card; moved since she looked, she is asked again.

**Event in the calendar** (`chat_meeting_dates.rs`, no new timer, no table). “Schedule” creates, for every member of the
chat with an account, an ordinary appointment in their own calendar, also for the person scheduling and also with the chat
muted; never for guests and outsiders, and a meeting started at once creates none. The appointment
is in the first calendar not hidden that the person created themselves; if they have none, one called
“Calendar” arises. It carries the title of the meeting (without a title “Meeting”), the start, 30 minutes duration (a meeting
has no end), in the person's time zone and in their language, and the calendar's reminder with one minute
lead time, the smallest value it knows (0 means “off” there). It comes, like every appointment reminder, only where the person
has switched appointment reminders on (default: off); their setting is not changed by this. It reaches a phone only as the
person has set up reminders, and only then stands in place of “has started” (above). The payload contains
`_meeting` (chat and meeting), and the calendar outputs it as `meeting`: in the appointment, “Open meeting” leads
back, in the meeting card of the chat, “Event in the calendar” (`date` in `GET /api/meetings`) leads to the appointment. The
identifier of the appointment is derived from meeting and person; the same request again creates nothing twice. If
someone cancels the meeting before its time begins, or someone leaves or loses the group, this person's appointment
goes into the calendar's trash (restorable there). Who leaves or loses the group also has
the notifications of its meetings marked done. A meeting that has begun leaves its appointment
in place. An error in one calendar leaves the meeting and the invitation in the chat intact. The scheduling
dialog names the people whose calendar entries failed (`calendar_failed`). When Lumen schedules the meeting
after approval, the organizer sees those names in the private response and receipt. They are never part
of the shared invitation. There is no automatic retry. Whoever joins the chat later gets the appointments of
the meetings still to come, of a repeating one from its next time on.

**Repeating** (migration 491, `chat_meetings.series` and `.rule`). “Repeat” in the scheduling dialog is the calendar's own
repetition; the first time is the first one the rule gives from what was entered, and the dialog names it. A time is a
meeting of its own (answers, transcript, recording, minutes, note in the chat); the next one is made as one begins, so a
server that was off makes one time and not every missed one. Each member has one series appointment in the rule's time
zone, so nine stays nine across clock changes; not coming takes out that day only. One guest link holds for all times.
Card and link stay with a time that has begun until the next one is nearer (weekly: the day a meeting held once stays),
so who starts late is still in today's. Card and invitation name how often, on which days and until when.
The card's “Cancel meeting” takes one time by its date or all still to come; who only ends the room of a time still ahead
(“End for everyone”) cancels nothing, and a page from before that finds the room empty is told to reload. What is
cancelled leaves the calendars, and everyone who has not muted the chat is told, by date.
The organizer can move one future occurrence to another future time in the calendar. The chat, reminders and guest
link follow the new time. Replies to that occurrence reopen, and who had said they are not coming gets it back at
the new time. Other members keep their own times and deletions.
Lumen uses `lumen_inbox_calendar_edit` with `change.occurrence` and waits for approval.
Changing this and following events or the whole series stays personal. To reschedule the whole meeting series
for everyone, cancel it and schedule it again. A series ends when nobody who may
cancel it is left. Lumen schedules and cancels with `lumen_chat_write` (`repeat`, `recurrence`, `cancel`), each time only
after the person allowed the card; a time that has begun it does not call off. A client that knows nothing of this sees
one time as an ordinary meeting, and nothing it sends cancels a time it did not name.

The organizer can move a one-off meeting by moving the original single, timed appointment to another
future time. The chat card and reminders follow the move, and the other members are told each time
unless they have muted the chat. The start time is shared, but each person
keeps their own duration, even when the organizer changes theirs first. Other members' copies follow
only if they are still single, timed appointments at the previous meeting start and outside the trash. Only who had said
they are not coming gets theirs back out of the trash, at the new time; a move makes no appointment for anyone.
The same rules apply when you take back a move. Deleting or restoring the appointment, making it a series
or an all-day event, cancelling one occurrence or moving it into the past affects only the calendar.
To cancel for everyone, use the meeting's cancel button in Chat.

The guest link (`/gast#…`) leads without an account into exactly this
meeting: title, who invites, time, then name and lobby. Otherwise a guest sees nothing of Lumen, not the chat
either. Renewing makes all earlier links worthless. The link is not stored but formed from identifier, number and the
LiveKit secret; a new secret changes all links.

Limits: there is no waiting room. “Remove” alone does not lock out: whoever is still a member or has the link comes
back; locking out means removing from the chat or renewing the link. Afterwards the old access token still suffices for up to
ten minutes, because a self-run LiveKit does not revoke it. Whoever was removed from the chat knows the
guest link until it is renewed. The same guest link shows the new time after a move.

**Recording.** Every member with an account can press “Record” in the meeting (guests cannot); everyone sees the whole
time that it is being recorded and by whom (an attribute of the participant that only the server sets). The recording
is made in that person's browser (`web/src/meeting-record.ts`): the picture is the shared screen, otherwise whoever
speaks, with everyone's sound, and no further service is needed. The pieces go to the server while it records
(`meeting_recording.rs`, folder `meeting-recordings` in `LUMEN_DATA`, no table). After the end, when the person leaves
or when nothing more has arrived for a minute, FFmpeg rewrites the file so that its length shows and one can jump
within it. It then lies in the person's Drive as an ordinary file and in the chat as their file message; their storage
limit and the reserve apply as for an upload. MP4 where the browser can record it, otherwise WebM; about 0.5 GB an
hour. If a browser cannot record, the button is missing. Whoever puts the meeting into the background in a phone's
browser may record nothing during that time.

**Calls and ringing.** Starting a meeting now rings the other members of the chat for 45 seconds.
In a group, the card names the caller and the group. “Accept” leads to the entrance, where you choose
microphone and camera and see whether a transcript is running. “Later” stops the ringing.
“Later, Lumen lets me know” also asks Lumen in that chat to let you know if someone mentions you or
makes a decision that concerns you. The question and its answer appear in your own Lumen panel.

In a one-to-one chat, “Call” opens the room immediately with the microphone on and the camera off.
The other person can accept or decline. The caller sees “Ringing …”, then “… declined” or “… is not answering”
with a way to write a message. Hanging up before anyone joins ends the call. If the other person never joined,
the chat records that they did not answer (`chat_messages.about`). “Ringing …” describes the time left to answer.
It does not confirm delivery or audible ringing. The caller cannot see anyone else's quiet hours or connected
devices. After the other person joins, a delayed status update cannot make the call appear unanswered again.

Muted chats send no notification. During quiet hours or “Quiet until” (unless the chat is allowed through by
`lumen_quiet_until`), the group gets a notification without ringing. A one-to-one call still appears silently
in an open browser. Outside quiet time, the browser notification also offers “Accept” and either “Later”
for a group or “Decline” for a one-to-one call.

The notification carries the end of the ringing in `origin.ring` and reports the seconds left in `ring_left`.
Reading it or posting to `/api/meetings/{m}/later` stops the ringing on all of that person's devices.
`GET /api/meetings` returns `ring.seconds` with the group name in `ring.group` or, for a one-to-one call,
the silent flag in `ring.quiet`. Only a one-to-one caller gets `call`, with the time left regardless of quiet
hours and the answer from `meeting_answers` (joined or declined with `{"declined": true}` on `later`).
When the meeting ends, each unanswered notification stays unread and is marked as missed. Joining, choosing
“Later”, declining or reading the notification counts as answering. Raising a hand uses LiveKit's data channel
(`hand`) and is stored nowhere.

**Devices and connections.** “Choose devices” in the room offers the same microphone, camera and speaker
choices as the entrance. This browser remembers each selection. If it cannot switch speakers, use system
settings. A field appears once the browser lists a device for it. Unplugging a device shows the replacement or
the missing device. If none is left, the microphone or camera stays off until you switch it on again, also when a
device appears later. A fallback does not replace the saved preference. Picking a camera does not turn it on.
If the enabled microphone keeps reporting zero, a private hint opens the device picker. The level check runs
locally, even without a transcript.

LiveKit reconnects automatically. The room distinguishes an interruption here from a lost connection to
a named participant. An interruption here ends only when LiveKit gives up. A one-to-one call waits for the other
person through a network change; if they do not return, the page leaves the room. Losing another participant
never closes a group meeting.

**Testing sound and picture.** Settings → “Server administration” → “Test sound and picture” enters a room of its own
(`POST /api/meetings/check`, administration only) without microphone or camera and says whether the way from this
browser works, and otherwise what to open.

**Transcript** (`meeting_script.rs`, migration 350). Off when joining. A member switches it on or off
(`POST …/script`); everyone sees it, guests too. Every device sends only its own microphone, sentence by sentence
(`POST …/speech`, WAV 16 kHz, at most 30 seconds, with the token from joining). Recognition happens on this server
with the speech recognition of dictation (without it nothing can be switched on); the audio is not kept. The only time limit guards
against a recognizer that hangs: for each window of 30 s five minutes, or four times what this server has needed before,
whichever is longer. The lines
belong to the chat: `GET …/lines` and `lumen_chat_read` read them, with the same rights as messages.
**Reading back** (web, `chat-script-view.tsx`): the side view “Transcript” reads `GET …/lines` for members of the chat from
when they joined, running or ended (no expiry, no size limit, no paging); guests never read it. It opens
at the note “Meeting ended”, in the bar of a running meeting and through every time `[mm:ss]` of the minutes
(seconds since the first spoken line; without a line within three seconds it says so and highlights none).

While it is off, a member reads at the entrance and below the title of the room that what is said does not get into
the minutes, with a switch; guests do not. A choice made at the entrance switches it on once inside, for that entry only.
Where the server cannot write what is said (`hears` in `GET /meetings`) the sentence stands without the switch.

**Minutes.** No run of its own: whoever switches the transcript on while no task for it is yet waiting in this chat gets from the page an ordinary, one-time
routine on `meeting.ended` in this chat (changeable and deletable under Routines; needs “Tasks”, a device without
the right says that it did not work). It starts one minute after the end, for the last sentences, and only if something was transcribed. At the end the note “Meeting ended” stands in the chat; if no transcript ran, it says
so and nothing starts. The text of the routine is one sentence that names the skill `lumen-chat` (“Write the minutes of the
meeting into the chat (skill lumen-chat).”); what the minutes look like (decided, open, tasks per name,
times [mm:ss]), how Lumen reads the lines and that it is written as a reply to the note is in this
skill (`server/skills/lumen-chat/SKILL.md`), not in the page code. It is also available if someone asks for the minutes
by hand. Routines already created keep their earlier text. Lumen writes with
`lumen_chat_write` only after permission. The chat shows its
reply to the note as a minutes card. Its button “Prepare request” puts a sentence into the person’s own Lumen column
(tasks, events, email drafts, asking again; theirs to change) and nothing starts until they send it. The suggestion follows any text already
in the draft. The column identifies the minutes by message number even when that message is outside the
loaded page and keeps that reference with the draft until it is removed or sent. Preparing the same request again preserves edits. People do not
reply to the note. While the transcript runs, “What did I miss?” in the meeting asks Lumen beside it, only for the asking person;
closing Lumen's column leads back to the meeting.

## Household

Contracts, devices and your own events with provider, reference, start, deadline,
notes and up to 20 deliberately chosen receipts. Receipts point to fixed
file versions. Personal and shared entries keep their
access rights; readers can view, editors change. Revision conflicts do not overwrite drafts.
Archiving keeps data and receipts; the archive can be loaded later.

A reminder exists only if you set one up under Routines or Lumen wakes itself;
both show there, and you can end them. Time zone, lead time and quiet time apply.
Which deadlines have their lead time open is calculated by the server (`lumen_news_since`, area
Household); whether and what is reported is decided by the run with `lumen_notification_send`,
after it has seen what earlier runs reported. No automatic cancellation,
payment or message. MCP needs the new, by default switched-off
household capability; file links additionally the artifact right.
See [Household contract](household-contract.md).

Meeting & Radio also offers optional local WAV voice-over of chosen
texts, with a separate model download and an 8 GB RAM requirement.
See [Voice contract](voice-contract.md).
