# Locked photo folder

## Use

The folder is personal. Viewing, downloading and moving back to Photos require the passkey or recovery key. It locks when you leave the view, when the browser tab is hidden and after five minutes without input. Passkeys need a supported PRF authenticator and a secure origin with a valid host name. A lost passkey and a lost recovery key together cannot be reset on the server.

After a one-time setup, selected photos can also be moved in while the folder is locked. For folders that are already set up, this needs one unlock: the browser creates a deposit key. Existing photos, passkeys and recovery keys are not rewritten in the process. New folders get the key directly during setup.

The browser encrypts the originals, metadata and previews, uploads the result and compares the encrypted bytes read back. Only then is the source removed from Drive. Album assignments, favorites, image notes and analysis results are removed; separate copies, notes and backups are kept. Version series and active photo tasks still prevent moving. On errors the source is kept.

In the locked folder, JPEG, PNG and WebP no longer have a fixed 64 MiB limit. Storage quota, free storage capacity, the existing transfer deadline and browser resources still limit the file size that is practically possible. This is not a change to the limits of other processing, import or analysis functions. Adding from the device leaves existing Drive copies unchanged. Moving back uses the existing Photos file upload and its format support.

## Keys and format

The existing 256-bit master key stays protected by passkey PRF and a separate recovery key. The additional RSA-OAEP-3072 deposit key uses SHA-256. Only the public SPKI key may be used for encrypting in the locked state. The private PKCS8 key is encrypted with a separate AES-256-GCM key derived from the master key. AAD binds it to the personal folder. Once set, deposit keys cannot be exchanged on the server side; replacing the passkey leaves them unchanged. Migration 178 only adds a nullable JSONB column and changes no existing photo objects.

New deposits use `LMPHOT02`: a 24-byte size header, a 384-byte random photo key wrapped with RSA-OAEP, encrypted JSON metadata, an encrypted JPEG preview and authenticated parts of the original of up to 1 MiB. The metadata length field includes the key wrapping. RSA label and AES-GCM AAD bind format, folder and asset; AAD also the part number and original size. The photo key is derived context-bound through HKDF. Each encryption uses a fresh asset UUID. Existing `LMPHOT01` photos stay readable, without re-encryption.

The server stores only encrypted content and key wrappings. It validates header, size, quota, ownership and immutable asset IDs. The existing GC journal protects the publication. On locking, the browser removes key references and preview URLs and aborts running requests. Numbers, sizes and times stay visible on the server side. Trustworthy delivered client code and an uncompromised device remain prerequisites.

A backup needs the database, the storage objects and the separately kept recovery key. On a rollback to old code, new `LMPHOT02` objects must be kept; old code cannot display them. This is no reason to reset database or photos automatically to the old state.

## Verification and delivery

The current state, the specific check results and the installed revisions are in the running Reader acceptance record under „Photos: Einwurf ohne Entsperren“ (Photos: deposit without unlocking). Synthetic browser data and temporary test databases do not replace a check with a physical authenticator. Pictus vault migration, videos and the final emptying of the protected trash are not part of this change.
