# Targeted desktop management

Under **Devices → Connection → Allowed capabilities**, “Manage Lumen services and
updates” is off by default. Together with “Requests to this desktop” it allows
fixed management actions through the running connection service. An action that
has been allowed once needs no additional local dialog confirmation.

- Check services: status of Lumen watcher, task service and connection service.
- Restart the Lumen watcher or task service; no restart of the connector itself.
- Check for a Lumen update: the existing updater determines the revision.
- Install a checked Lumen update: exactly this revision through the existing
  updater, including its file check and lock. No system packages and no arbitrary
  commands. If the existing installation needs operating system rights, their
  local authorization remains required.

**Delegate management** authorizes another active Lumen account only for the
chosen actions. A server administrator gets no implicit device rights. Changing or
revoking a delegation invalidates tasks that are still waiting. Every action
checks the rights again immediately before execution. Local operating system
actions that have already begun cannot be taken back retroactively by revocation.

A status per target, 30 minutes validity and a fixed receipt. A lost response is
queried with the same request identifier. The connector logs the delivery before
the start and repeats no action that may have been executed. A process abort can
therefore leave an unconfirmed status instead of a falsely successful one. There
is no automatic repetition of installations.

## Schedules and rings

The selected action and target devices can be saved as an hourly, daily or weekly
schedule from a chosen time. A group serves for selection; later group changes do
not extend any share. Pilot and production rings are named groups with separate
schedules. Installations stay pinned to the explicitly checked revision, not to
“the latest at the time”. Missing rights or a full device queue visibly pause the
schedule. A missed run is made up once, no backlog is worked off. Removing a
schedule stops future runs; tasks already issued keep their deadline.


## Device workspace (Connector 1.3)

The single device view shows supported and allowed operations directly at the
selected desktop. `system_read` also allows the owner the fixed read-only
operations `services` and `update-check`; locally, the one-time system permission
is required for this. Restarts and installation stay tied to `manage`.
Delegations still require `manage` and their specific rights. A reader profile
cannot install restarts or updates. Individual change tasks are confirmed in the
browser; additional native dialogs are not needed for these allowed fixed
operations.

Groups, delegated management and schedules remain available through **Multiple
devices** or **Connection → Delegate management**.
