# Files, versions and server sources

Uploads are stored on the server as immutable UUID objects. The same name is
a conflict; a confirmed new version needs the current file ID.
Parallel changes do not overwrite each other. Earlier versions stay
downloadable. By default there is no per-account file quota. Set
`LUMEN_USER_QUOTA_BYTES` to impose one in bytes, including earlier versions.
A storage target's budget, where one is set, and the disk reserve still apply. Failed uploads
remove their temporary content.
File and folder shares are described in [Lumen Drive](files.md).

## Providing server/NAS sources

For optional NAS sources, first set up a permanent local root,
for example `/srv/lumen/source-roots`, and mount the NAS specifically as the sub-mount `photos`
below it. Do not make the optional NAS mount itself the required
container bind. The [storage contract](storage.md#disk-smb-or-nfs)
explains mount propagation and availability limits. Only the subpaths you want
are released in the source catalog. For browser access, `api` is enough; for
photo imports, `worker` also needs the same release. Example override:

```yaml
services:
  api:
    volumes:
      - type: bind
        source: /srv/lumen/source-roots
        target: /sources
        read_only: true
        bind:
          create_host_path: false
          propagation: rslave
    environment:
      LUMEN_SOURCE_ROOTS: '{"photos":{"path":"/sources/photos","title":"NAS · Fotos"}}'
  worker:
    volumes:
      - type: bind
        source: /srv/lumen/source-roots
        target: /sources
        read_only: true
        bind:
          create_host_path: false
          propagation: rslave
    environment:
      LUMEN_SOURCE_ROOTS: '{"photos":{"path":"/sources/photos","title":"NAS · Fotos"}}'
```

The local root must exist before the containers start and be set up for the
required mount propagation. `create_host_path: false` prevents the host
folder from being silently created again; if the root is missing, this stops the containers from starting.
A direct bind of the optional NAS would therefore not solve availability.
The change takes effect when the affected containers are recreated.
With the ready-made container package, the override is in the private installation folder;
then use the printed Lumen starter with `start`. Source installations
use their existing Compose call. Do not replace existing mounts without checking them.

In **Lumen Drive → Origin → Connect a source**, the server administration chooses
one of the provided names. `POST /api/sources` only accepts `root_key`
and assigns the source to the administrator’s personal account. Free
server paths are not entered in the browser. Other
accounts get no access through this. `GET /api/source-options` is also
administrative; lists and contents check the existing resource rights.

The interface shows origin, relative folders and sizes. Preview and download
do not follow symlinks; absolute paths and `..` are rejected. At most
1,000 entries are delivered per folder; larger lists are marked as truncated.
The direct web source download is limited to 64 MiB. Large regular Drive files
and photo imports have their own [source reading and work budgets](large-sources.md).
The source stays read-only. Missing or unreadable configured paths report an
error. **Limit:** the plain source reader checks no mount marker; an empty
folder that still exists after the NAS is unmounted can therefore look like an empty
source. It does not create a replacement folder itself. The marker check of managed
[storage targets](storage.md) is a different contract. SMB/NFS/WebDAV are not mounted on the host
by this source endpoint. Credentials belong in the private mount or Vault
configuration, not in the published source description.

Source contract: `rust/src/project_source.rs`; checks: `tests/test_sources.py`.
