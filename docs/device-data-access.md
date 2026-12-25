# Lumen: account data and device access

User contract of 2026-10-11. Source change; no personal switch yet.

## Behavior

- Disconnecting revokes device and backup access. The device stays visible as
  orphaned. Server-bound views lose their connection; downloaded originals,
  local notes, projects and vaults are not deleted.
- Data belongs to the account. The account owner decides on the server whether to
  keep it, delete it in the respective app or make it available to devices.
- Sharing applies to whole areas: all projects, notes, Drive files, memory,
  conversations/results, Vault and settings. It uses the existing device
  capabilities and individual content rights; no second permission system. A
  replacement PC is paired anew and gets fresh keys. Several devices may receive
  the same areas at the same time. No automatic inheritance or transfer of keys
  of a disconnected device.
- Devices → Server data shows and changes this sharing. Connection rights for
  system queries/management are kept. Concurrent changes are detected through
  the existing permission version, not overwritten.
- Sharing data allows the respective access and sync; it starts no upload of
  local content. On the desktop, the user explicitly sets up sync under
  Settings → Server & synchronization. An existing local area must not be
  silently bound to another account when switching. Sharing is not a new filter
  for the context of server AI tasks; the separate knowledge and AI shares still
  apply to that.
- Backup histories stay bound to the device. The existing time-limited recovery
  share makes old backups available to another device without reactivating the
  old device. The key stays with the user.

## Historical decision on the local data (2026-10-11)

The user's decision at the time was: the old server data and the old backup
history stay on the local server. This is no evidence of today's personal
installation or data state.

The old server data and the old backup history stay on the local server.
Production starts with new backups. The existing local data stays on the user's computer.
There is no task to migrate the former list of titles to production.

## Interface and points of change

`GET /api/devices/{id}/data-access`: `areas`, `revision`, `revoked`.
`PUT /api/devices/{id}/data-access`: `areas` (list of existing data
capabilities), `revision` (expected permission version). Owner check, 404 for
other people's devices, 409 for orphaned devices or an outdated version, 422 for
unknown areas. Non-data capabilities are kept; an unchanged repetition is safe.

Sources: `rust/src/devices_registry.rs`, `web/src/device-data.tsx`,
`web/src/devices.tsx`, `web/src/device-pairing.tsx`,
`desktop/lumen_connect_gui.py` and its matching native mirror module. No new data
model and no additional dependency.

## Acceptance

`tests/test_device_data.py`: owner limits, several devices, area access, version
conflicts, repetition, preservation of other rights and data after
disconnection. `python scripts/check_native_pairing.py`: pairing without
activating local upload, local content unchanged, deliberate
consent/rejection. `scripts/check_device_data_browser.cjs`: selection, errors,
repetition, switching between devices, orphan to target device, German/English
and narrow view. Web: `npm --prefix web run build`; tests:
`.venv/bin/pytest -q tests/test_device_data.py`. An isolated staging test and a
release check are still needed before a personal switch.
