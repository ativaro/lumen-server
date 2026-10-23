# Lumen Vault device unlock

Scope: opt-in native biometric unlock of the personal mobile vault, plus the existing browser passkey/PRF unlock. The vault version transport stores encrypted KDBX; published entry metadata and
approved single-secret connector use are separate contracts, described in
[Vault](vault-web.md) and [MCP delegation](vault-mcp-sessions.md). No server login or storage permission is replaced by device unlock. No dependencies or product workspaces are added.

After successful passphrase unlock the user may enable device unlock. A separate native confirmation names server and account. Credential hashes (equivalent to a vault unlock secret, never harmless metadata) go only to a dedicated iOS Keychain item protected by `WhenPasscodeSetThisDeviceOnly` and `biometryCurrentSet`. Each read uses a new LAContext. No device-passcode-only fallback, sync, backup migration, plaintext preferences, or logging. Passphrase remains recovery after biometric changes. Logout/account replacement removes the device item. Native requests must be from the exact main-frame HTTPS mobile-vault document and match the authenticated native user, personal scope, and unexpired session. Background/close invalidates pending authentication and tears down WebKit/worker.

Browser passkeys use the existing PRF-derived HKDF/AES-GCM wrapper, bound to origin/user/vault. Native Face ID is independent of a site's Apple Associated Domains, so self-hosted servers continue working. A browser passkey is not silently converted to a native biometric item. Embedded native passkeys require a separately verified associated-domain/PRF path; current browser wrapper remains browser-local.

Acceptance: wrong origin/port/page/frame/user/scope and malformed bundles rejected; native enrollment requires explicit consent; cancellation/background produces no credential reply; fresh biometric authentication required for read; current-set invalidation fails closed; removal/account logout leaves no item; passphrase and browser PRF recovery unchanged; synthetic simulator only. These are bounded synthetic checks, not physical biometric qualification or an
independent cryptographic audit. Native client deployment is a separate release.
