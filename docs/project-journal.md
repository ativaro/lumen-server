# Lumen project journal

The journal connects project status, history, tasks, sources and conversations.
The desktop project app today opens the same server interface; there is no second
native project editor and no automatic local project replica.

Projects link originals, do not move them and grant no additional read rights.
Drive, Notes, Photos and conversations keep their owners and shares. There is no
global project selection, see [resource contract](account-resources.md).

## Asking questions in a project

The current journal composer starts a bound [project conversation](project-conversations.md).
Its sources are managed in the project; the chat does not demand the old manual
source selection again before every message. Permitted tools read only this
project and its shared stored sources. PDF, Office and text contents use the
[limited document reader](large-sources.md); an image or video reference is no
promise of complete interpretation of the content. Resource rights, AI consent,
device shares and current versions apply before every access and before earlier
source answers are reused.

Answers stay personal conversation content. An authorized write access can add
the reference to the project without sharing private conversation content with
all members. Tasks and code actions follow their own
[current contract](projects.md); a source link starts no execution.

## Historical journal/card acceptances of 2026-10-13 to 15

The following native migration and image evidence describes the state of that
time; it is no evidence of a present-day automatic takeover of local project
data.

## Existing data and checks

The native migration keeps already existing project IDs from `project_rooms`.
Unbound stored rooms become journal collections once. Originals, drafts, sources,
pins and separate filing locations are kept. The old data stays readable for
migration and evidence; no room capture/restore function is activated.

Test evidence is in the release `20261013-projectjournal`: database migration on
a restored clone, reading back an encrypted backup, browser interactions, native
reference/conflict/migration cases and a real source question in the installed
staging worker with a synthetic account and subsequent DB/engine cleanup.
The production release additionally requires the final transition of the existing
Drive data.

## Card overview (2026-10-15)

Server and desktop use mockup 1: a wide overview with project cards, search, a
separate active/archive filter and the three most recently edited projects.
A card opens the existing project journal; “All projects” leads back.
The cards show actual titles, descriptions and modification dates. There are no
invented content counters. DM Sans, colors, spacing and the 3/2/1 column
geometry are shared; the existing app navigation stays platform-specific.

The change concerns only presentation and navigation. Project IDs, references,
permissions, originals and existing storage/conflict checks are kept.
Checks: browser with synthetic API responses for navigation, search, archive,
drafts, conflicts and 390/768/1440 px; native isolated DE/EN tests as well as
rendered Qt views at 1400/900 px. Release records: `20261015-projectcards`
(server) and `project-cards-20261015` (desktop).
