# Computer files

The common `take` / `put` implementation for Lumen Desktop and Server. Each caller
resolves its paths and passes an open directory and a single file name. `put` also
takes the transfer receipt, offset, bytes, total size and SHA-256.

Reads return at most 512 KiB per chunk, only accept regular files and do not follow
the final symlink. Writes assemble a hidden `.lumen-<receipt>.part` beside the
destination and give it its name only after checking the complete checksum.
An existing entry is never replaced; identical content returns `done` again.
An interrupted transfer can leave its partial file beside the destination.

This directory is the source. The Server imports a committed revision with
`scripts/update_shared_crates.py <desktop-checkout> computer-files`; its checked
copy lives under `rust/shared/computer-files`.

The implementation was moved from the Server and retains its AGPL-3.0-only license.
