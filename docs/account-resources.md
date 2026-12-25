# Personal apps and independent projects

Drive, Photos, Notes, Inbox, Audio Studio, Household and the personal settings
belong to the signed-in account. A project is not a precondition for using them
and not a global filter. Lists contain only resources that the account may
currently read. New content is created in the personal destination or in the
explicitly chosen folder; existing resources keep their ID and rights.

Projects link selected materials, conversations and tasks. Project membership
grants no additional rights to originals. Removing a reference does not delete
the original. Project-related questions use explicitly chosen sources and create
a personal conversation task.

## Interfaces

- `/api/me` and `/bridge/me` return account data and `can_create`, no global
  area selection. Resources return their own `can_write`.
- Continuations and edits resolve destination and rights from the specific
  resource ID.
- Unknown query parameters choose no destination and are treated as everywhere
  else. Old stored write requests may only repeat their unchanged receipts or
  check equality with a destination already determined on the resource side.
- In shared answers, AI lists filter the recipient group before pagination;
  explicit sources that are not permitted are rejected. Publishing private
  conversation content to additional readers needs a manual preview.

## Migration of existing data

Migration 105 separates project identity and memberships from storage; 106
introduces separate photo library IDs; 107 separates album references from
storage and still checks album and original rights. No originals are deleted or
moved to another account solely because of this change.

Migration 159 removed the former area tables and their columns, migration 194
the last transition columns; ownership and rights run through `data_owner`.
Encrypted configurations and old local queues can still contain former
identifiers; they choose no destination.

Old Desktop Drive bindings of a whole area without a specific folder ID are
paused. Files, staging and queue are kept. They must not be replaced by removing
and re-creating them. The current usable migration path with preview, receipt
and preservation of conflicts is described in [Drive sync](drive-sync.md); its
runtime acceptance stays tied to a release. New specific folder bindings and
resources that are already bound unambiguously are separate from this.

## State of checks

The common local backend/browser state is checked; a source check is no
confirmation of the installed version. Staging, simulators and production are
accepted as one related candidate with a backup and a way back. Historical
acceptance reports describe the contract of their time and are no evidence for a
current global project/workspace mode.
