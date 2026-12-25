# Updating Lumen

The current way is described under [Server updates](server-updates.md): private
Forgejo channel, Rust updater, encrypted backup, installation check and
recovery after an abort. It is operated in **Settings → Administration → Server updates**.

The earlier source archive updater was removed. Existing data and older
backups were not changed by this. Kubernetes stays with the existing
Helm/GitOps administrator.
