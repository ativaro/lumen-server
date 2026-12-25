# Lumen Staging Simulator

This tool is a **local, already set up development fixture**,
not part of the normal Lumen Server installation. It needs the matching
desktop modules and test profiles named below. Historical native Notes/
project checks must not be passed off as proof of current desktop interfaces,
which are now server-based. For a new candidate, its
modules and the tests actually needed must be assigned deliberately.
The documented successful staging runs apply to 11.10.2026.


A local control window with two synthetic desktop profiles and its own
non-admin account on the project's staging server (a fixed address in
`scripts/staging_desktop_simulator.py`). The simulator uses
the existing native synchronization modules and real HTTPS endpoints. Staging is
fixed; production and unmarked desktop profiles are refused.

## Usage

Open **Lumen Staging Simulator** in the start menu. **Staging öffnen** (open staging) leads to the
devices. Sign in with the test account in the browser; email and test password can be
copied in the window. The password clipboard is emptied after 30 seconds
if it still contains the same value. Existing browser sign-ins
are not switched over automatically.

- **Desktop A/B verbunden** (connected): project, note and Drive synchronization every ten seconds while the window
  stays open. Unticking stops the contact of this profile. After
  about 90 seconds the server shows “Unavailable”. Closing stops both profiles.
- **Jetzt abgleichen** (synchronize now): synchronize only the ticked profiles.
- **Funktionen testen** (test functions): use both profiles, even if they were switched
  offline before. Six check groups with real server data and a report.
  Vault and backup are checked through this test button, not at every periodic synchronization.
- **Gerätestatus** (device status): show server-side identifiers, last contact and backup time.

A running test prevents the window from being closed until its bounded
network/process calls are finished. Errors stop automatic repetitions;
after fixing them you can continue with “Jetzt abgleichen”. Reports remain visible at the
next background synchronization.

## Checks

| Check | Evidence |
| --- | --- |
| Pairing | Short-lived pairing request, preview with account/origin check, approval, own tokens A/B |
| Projects, notes, Drive | Native data from A through staging to B; server change back to the desktop |
| Offline conflict | Local editing without network; parallel server change; both note versions are kept and reach B |
| Vault | Real synthetic KDBX, transferred encrypted, download hash checked, opened on B; repetition uses native CAS-protected adoption |
| Backup | Restic init/backup, `check --read-data`, restore into a temporary folder, exact content comparison; real backup status messages |
| System diagnosis | Task → takeover → result; explicitly synthetic CPU/RAM/disk/network values |
| Rights | Withdraw Drive right → 403 → restore original rights |
| Revocation | Revoke a third, separate test device → old token receives 401 |
| New lifecycle | If rolled out: native disconnection, visible orphan, retention decision; otherwise `UNAVAILABLE`, no success |

The simulator executes no shell commands delivered by the server and starts
no desktop applications. KDE, GUI remote control, Wake-on-LAN, updates, real
hardware, AI/provider answers and passkeys are not accepted. The
control window is not a complete desktop VM and not an agent running permanently in the cluster.
Vault data and backups are real encrypted test data;
the fixed vault test password is explicitly not suitable for personal data.

## CLI and setup

Prerequisites of this development installation: `/usr/bin/python` with PySide6,
a neighboring desktop repository (earlier prototype, folder `files`; not part of this repository), `.runtime/restic` and the
installed lab broker `~/.local/share/lumen/vault-lab/bin/lumen-vault-lab-broker`.
TLS certificates are checked normally. The staging host name must be
resolvable and reachable from the host. No dependencies are installed afterwards.

From the `lumen-server` repository:

```sh
python scripts/staging_desktop_simulator.py gui
python scripts/staging_desktop_simulator.py status
python scripts/staging_desktop_simulator.py tick --profiles A
python scripts/staging_desktop_simulator.py test
```

Only for a new simulator installation, with a private JSON file containing the
fields `email` and `password` of the staging administrator:

```sh
python scripts/staging_desktop_simulator.py setup --admin-file /private/path/staging-admin.json
```

In doing so, its own account is created via an invitation. The admin access
is neither copied into the simulator profile nor used for tests. Repeated
setup uses existing profiles. A temporarily lost response path during
registration can be tried again with the same state.

Test exit codes: `0` fully passed, `1` errors, `2` no errors in the
available checks, but functions are missing on the target server.

## Data and limits

State is under `~/.local/state/lumen-staging-simulator` (0700), access and
tokens in private JSON files (0600). A/B each have their own HOME, XDG,
SQLite, notes, Drive, Vault and backup directory. Child processes receive
no personal environment variables, D-Bus connection, model keys or
personal sync configuration. This is test profile isolation, not a
sandbox for arbitrary foreign code.

`last-report.json` contains check results and hashes of the most important native
modules used. The simulator uses the current source state; these hashes
make the tested client version traceable. No server images are
built or rolled out by the program.

Test data is kept on purpose so that it can be checked in the server.
Every test run creates a small project, notes/conflict copies, a Vault version,
a backup snapshot and a revoked lifecycle test device. There is no
automatic deletion. The test account can be deactivated through the
server administration when tests are completed; that deletes no data or backups.

## Verification of 11.10.2026

All eight check groups passed against the real staging with Seaweed storage, also
on repeated runs. The browser shows A/B, the synthetic system status,
backup and the offline state. The Qt control window starts the real test process
and visibly marks missing functions. Boundary and UI tests check
the production lock, profiles, rights on local files, environment isolation,
registration repetition and error/partial completion states.

The disconnection/orphan/retention flow and the approval of whole data areas
are included in the running staging version. Last complete run on
11.10.2026 at 18:42:50 UTC: `PASS` eight times, no missing function.
In addition, an isolated desktop was checked over two real HTTPS origins
(local test user → staging → back): revocation, new scopes,
retained local files and new keys on the way back. This operator check
is under `.runtime/device-data-access/cross-origin-check.py`; the normal
simulator stays technically limited to staging.

## Independent operating checks

In addition to the CLI, `QTest` can operate the real control window, even without
screen sharing and without controlling the personal desktop:

```sh
python scripts/check_staging_desktop_ui.py --offline
python scripts/check_staging_desktop_ui.py
```

The local run uses a temporary synthetic account without network access
and checks both device switches, the offline button path and the visible message for
missing functions. The staging run additionally clicks device status, synchronization
and function tests; their real workers and exit codes must be successful.
It creates the same test data as the existing function test. No production access.

Result and screenshot: `~/.local/state/lumen-staging-simulator/ui-reports/`.
Exit 0 = passed, 1 = failed, 2 = blocked by unreachable staging.
An HTTP error is not counted as success. Each worker gets
at most 15 minutes; after a timeout, check any child processes before repeating.
No guarantee for complete KDE/hardware/model operation.

Mobile counterpart: `lumen-mobile/scripts/test-ui` and
`lumen-mobile/tasks/autonomous-simulator-tests.md`. It uses Apple's
XCTest on the Mac and returns UI screenshots together with a structured result.
