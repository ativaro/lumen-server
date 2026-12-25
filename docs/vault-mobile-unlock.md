# Lumen Vault: mobile approval

The personal server vault can additionally be opened through a connected iPhone. Master passphrase, key file and existing passkey stay directly usable. Shared vaults are not part of this approval.

In the browser or embedded desktop Vault, choose “Unlock with Lumen Mobile”. In Lumen Mobile, open the unlock request, compare the requesting client and the six-digit check number, and approve explicitly. A configured device unlock demands Face ID/Touch ID again even when the iPhone Vault is already open. Without device unlock, first use the master passphrase locally. The complete personal vault is opened on the requesting client; this goes further than a single tool action. A tool action still needs its own specific confirmation.

Only the same account binding with an active mobile Vault share may confirm. The request, valid for two minutes, binds the exact requesting session, device authorization, current vault version and a new RSA-OAEP3072/SHA256 key. The private RSA key is not exportable and lives only in the requesting view. The iPhone checks the decryption of the requested version locally and encrypts the key material for this recipient. A server random value flows into the check number and the OAEP context. The server only relays ciphertext; expiry, revocation, version change, cancel and one-time retrieval are checked. When the requesting page is left, the private key is discarded. The existing trust model for browser code delivered by the server still applies; this is no protection against maliciously replaced same-origin code.

The open Mobile app reloads waiting requests. Optional APNs opt-in sends exclusively a generic notice and the request identifier; tapping loads fresh authenticated requests and approves nothing. APNs delivery is a hint, not a precondition for master passphrase, passkey or foreground approval. Native Face ID unlock stays local in the protected, non-synchronizing keychain.

## Optional push operation

Server: `LUMEN_APNS_KEY_FILE` (absolute, owner-protected P256 PEM key), `LUMEN_APNS_TEAM_ID`, `LUMEN_APNS_KEY_ID`, `LUMEN_APNS_TOPIC`, `LUMEN_APNS_ENVIRONMENT` (`production` for TestFlight, `sandbox` for development). Provide the key only as a protected secret mount, never in the repository. Restrict separate Apple APNs keys to Lumen Mobile and the respective environment. The signed app needs the matching `aps-environment` entitlement and an updated provisioning profile. This is independent of the App Store Connect release key.

The iPhone needs `vault_sync` and for push additionally `notifications`. Enabling and disabling are explicit. Device push tokens are stored encrypted, bound to session and authorization. Registrations use a revision comparison; switching off raises the revision and prevents a late reactivation by an older request. Once expired or revoked shares are not renewed automatically. Provider errors contain no device or signing tokens in the log.

## Checks

`npm run test:vault`, `npm run build`; API tests `test_vault_remote_unlock.py`, `test_rust_mobile_push.py` plus existing Vault and device cases. Reproducible browser acceptance: `npm --prefix web exec -- vite --config tests/vault-remote.vite.ts`, then run `web/tests/vault-remote.browser.js` through the Playwright CLI (replace `ARTIFACT_ROOT` with the local output path). It uses real Vault/RSA building blocks and synthetic network/keychain, no real Face ID sensor. iOS SDK/simulator check and real APNs delivery are separate acceptance steps.

Apple primary sources: [APNs connection and signing token](https://developer.apple.com/documentation/usernotifications/establishing-a-token-based-connection-to-apns), [push requests](https://developer.apple.com/documentation/usernotifications/sending-notification-requests-to-apns), [APNs registration](https://developer.apple.com/documentation/usernotifications/registering-your-app-with-apns).

## Individual tool requests

A `vault_use_requests` request is not a full unlock request for another client.
Lumen Mobile reloads both kinds separately. The notice “Review Lumen
access” opens exclusively the currently authorized tool request through
`mobile-vault.html?vault_request=<UUID>`. The web view checks owner,
vault area, membership and current version. Shared vaults can be opened here
locally by passphrase with their existing rights; the native
device unlock stays restricted to the personal vault. Without an identifier
the normal mobile vault view stays.

A service target that is not yet permitted stays visible as a request that can be reviewed.
Neither a network call nor a decryption takes place. Only a complete
browser administration session can permanently permit the exact target explicitly;
HTTP requires a risk confirmation for this. Paired desktop/mobile sessions
receive no administration rights. After that, local passphrase, passkey
or configured device unlock and the specific one-time action approval remain
separate steps. Immediately before key access and execution, the
current request is checked again. Rejecting is possible even with a blocked target.

New tool and unlock requests wake the native API sender after the database
commit. It combines wake signals and reads due requests from the database in
limited pages. An advisory leader prevents duplicate local
senders. Only the native API service gets the APNs key; workers do not get it.
The mobile push contains a generic notice and
`lumen_vault_use_request`, never service names or secrets. It approves nothing.
Expired, withdrawn or outdated requests are checked again before delivery.
After a restart the sender reads still valid requests again; a notice
can arrive more than once. A finished or expired request is not released
again by this. The authenticated foreground query remains authoritative.
After approval, Lumen can read the actual
result with the status tool; a general automatic continuation
of old tasks is not claimed by this.
