# Service check in the side panel

Under Devices → Check services, the approved check panel (draft 2) opens
to the right of the device. On narrow screens it is above the device details.
It shows actual individual checks of server connection, Lumen watchdog and
task service. Overview and History can reopen stored checks.
Closing does not end a check that has already started.

Connector 1.5 queries exclusively systemctl --user show for these three fixed
services. No services are started or changed. Before the check and
every interim report, the current rights are checked. Interim reports
go through /bridge/actions/{id}/progress, with the existing device/account binding,
revision and expiry time. Results already reported remain immutable;
a successful completion must match all three individual reports.
Migration 052_service_progress.sql adds the bounded progress column.

Active means healthy; failed or unexpectedly stopped means a
problem. Inactive with autostart switched off is permissible. Missing services,
timeouts and unknown states are shown separately. Old
clients continue to deliver final values, but no artificial interim states;
inactive without a known start setting counts as unclear.

Checks on 06.10.2026:
- 147 passed/6 skipped in the isolated state from cb5d287 plus these changes.
- Browser: real fixture state sequence 0/1/2/3, problem/intentionally inactive,
  interruption, old results, closing/reopening, DE/EN and 390/768/1440 px.
- Native HTTPS check: server stores 0/1/2/3 results, subsequent completion,
  withdrawal of permission and native opt-out setting passed.
- Production build, Ruff and installed connector copies checked.

The overall check in the jointly edited working directory met knowledge/file migrations
changed in parallel and failed (58 errors). Therefore
final tests and installation were done from a separate source state and a
separate test database. These foreign changes were not published along with it.

## Service check (Connector 1.5.1)

The side panel reports each of the three check steps individually. A successful
`oneshot` service may be inactive after its execution: “Healthy – Ready ·
runs on demand”. A failed last run remains a problem.
States that cannot be read remain unclear. This check reads only systemd status
and starts no services. Results already stored are not
reinterpreted; after a connector update please use “Check again”.

Re-check 1.5.1: 149 tests passed/6 skipped on the isolated state
a17331f plus correction, browser check and actual local services passed.
An unsuccessful oneshot run remains covered as an error.

## Progress for all device actions

Checking/installing updates, restarting services, system status, Wake-on-LAN
and app/file handovers also have an action panel. Direct device actions open
it at start; overview, activities and history open the same receipt again.
Shared diagnosis and administration offer the panel per target device. Automatic
status queries open no interface unprompted.

The ring counts confirmed steps: acceptance by the server, takeover on the desktop,
received result. `claimed` shows the running action, but no invented
installation percentage. Errors, refusal and expiry remain visible; unknown
execution consequences are not shown as successful. Services keep their
individually reported check steps. The existing receipts and permissions
remain authoritative, no new API or migration is necessary.

Results show measured values, service states or the checked/installed revision.
Wake-on-LAN at first only confirms the sent signal. Only a fresh contact
of the target device after the task shows “Device connected again”. Only reading queries
have “Check again” in the panel; changes continue to use the regular action path.
Closing cancels no task and reopening starts no new one.
