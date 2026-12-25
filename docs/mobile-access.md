# Lumen Mobile: additional server areas

## Permanent device connection

The access session stays limited to seven days. An authenticated mobile device
can register a renewal key with `PUT /api/auth/mobile/renewal` and renew the
session with `POST /api/auth/mobile/renew`. The server stores its hash; the
random key stays in the device-bound iOS keychain. The app stores the next key
and the operation ID before sending. A repeated request with the same old key,
follow-up key and operation receives the same response, cached in encrypted
form. Other repetitions are rejected.

The renewal hangs on the existing user, mobile device and session record.
Account recovery, signing out or device revocation remove this authorization.
Current device shares continue to apply. Renewal unlocks no vault.
With a valid permanent pairing, push remains possible even after the access
token has expired; opt-in, user state and permission revision are still checked.
For sessions that have already expired without a registered key, one regular
sign-in is required once; existing data is not rewritten.

Checks: `tests/test_mobile_renewal.py`, Mobile `MobileRenewalTests`,
`MobileRenewalTransportTests` and `MobileRenewalRecoveryUITests`.

## App shares

The mobile app catalog is at `GET /api/mobile/catalog`. `supported_apps` names the areas supported by the server; `apps` contains
the subset allowed for the current device. Current mobile interfaces can
therefore show supported but not shared apps with a lock. Personal content stays
bound to the account; projects are explicitly linked collections of existing sources.

Additional mobile shares:

| Area | Access |
|---|---|
| `projects` | Read project list, journal and authorized linked sources |
| `code` | Read Code collection/definitions, load existing isolated small app |
| `notifications` | Read own notifications and change state bound to a revision |
| `translate` + `tasks` | Text processing without tools, progress and result |

Existing pairings receive no new areas through an update. The account owner
manages them under Devices → Server data. New pairings contain the supported
areas; areas that are not needed can be withdrawn.

`GET /api/tasks` returns only metadata to mobile sessions. Individual answers
are still at `GET /api/tasks/{id}`. Browser/desktop contracts keep their previous
representation. The existing resource and account rights apply in addition to the
device share.

Saved change proposals can be reviewed and decided on mobile. Besides `tasks`,
Notes proposals need `notes`, memory proposals `memory_sync`; linked notes also
need `notes`. Preview and decision check these rights; the decision locks the
current mobile shares within its transaction. Document revision, expiry,
immutable proposal and a decision already made remain authoritative. Unclear
responses are read back, not submitted as a new change.

Unclassified routes stay blocked for mobile sessions. In particular,
code/project editing, arbitrary device administration and general service access
are not released by these new read rights. The server sign-in does not replace a
vault unlock.

Acceptance: `tests/test_mobile_hub.py`, `tests/test_mobile_scopes.py`,
`tests/test_mobile_login.py` and `tests/test_proposals.py`; in addition,
separate native staging operation checks in the Mobile repository.

## Deployment 2026-10-17

Checked on staging and production with existing data/rights. 32 focused server
checks passed, including small Code apps and a responsive preview frame. Native
build 13 checks as well as browser device shares and desktop A/B checks of
existing data complement the API tests. No new dependency or database
migration. Encrypted backups read back; production data and existing device
shares hash-identical before and after the switch.

Code and project editing, device administration and further server apps are not
additionally released to mobile sessions by this. Legacy storage fields in the
database remain internal migration/ACL limits; there is no new product area or
global project mode.
