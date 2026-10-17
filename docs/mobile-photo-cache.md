# Lumen Mobile photo transfers

Lumen Photos already publishes small JPEG `thumbnail` and `preview` variants through its existing fenced photo jobs. Mobile grids continue to request `thumbnail`; the full-screen viewer requests `preview`. This change does not introduce request-time image processing or a new storage destination.

For an already prepared image, the native app keeps at most 32 MiB / 90 validated byte payloads in a current-process LRU cache, plus the existing decoded-image cache budget of 24 MiB / 90 images. Keys include the verified HTTPS origin, account ID, file ID, image variant, source revision, and preview processing timestamp. No image cache is written to disk or included in backups; Vault content never enters this cache.

Every reuse sends an authenticated conditional request with the exact previous SHA-256 ETag. The server checks current mobile grants, account access, the current original, its photo-library membership, and the selected variant before returning `304`. A matching `304` transfers no image body and opens no object-storage stream. Changed variants return their new bytes and ETag. The cache is not an offline photo library: a network or authorization failure cannot return cached bytes.

Native session, permission, and background invalidation clears the caches and increments a generation fence. An earlier transfer cannot refill the cache after invalidation. Background transitions also clear displayed image state. Ordinary photo events reload metadata and revalidate visible images while retaining eligible bytes for conditional reuse.

Only a mobile-device photo response uses `Cache-Control: private, no-cache` and `Vary: Cookie`. Browser photo responses retain `private, no-store`; other API responses retain `no-store` by default, including account and Vault responses. Mobile uses an ephemeral URLSession without a URLCache or cookie jar.

## Verification and limits

- `tests/test_photo_cache.py` covers body-free/object-store-free reuse, foreign-account rejection, disabled-library and trashed-original rejection, mobile grant withdrawal before `304`, changed variant invalidation, and the non-photo `no-store` default.
- Mobile `PhotoCacheTests` covers account/origin/variant/revision key separation, bounded strong validators, strict byte/count LRU eviction, and late-transfer fencing after clear.
- The deterministic prepared-JPEG fixture transfers its full body initially and zero image bytes on the validated second request. This proves byte and object-read savings; it is not a claim about measured end-user latency over a mobile network.
- Unprocessed images retain the previous bounded JPEG/PNG original fallback (up to 32 MiB). Such originals still cost a full download; the cache does not start heavy processing jobs automatically. Prepare their previews through the existing Photos workflow to obtain the smaller transfer path.
- Reuse is limited to the active session/process. Backgrounding, logout, or permission withdrawal clears it. There is no persistent disk cache.
