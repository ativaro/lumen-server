# Administration on the host

Update management is now in Lumen under **Settings → Administration → Server updates**.
The separate Rust service stays reachable even when the application restarts:

```sh
./lumen updates status --directory /srv/lumen/instance
./lumen updates check --directory /srv/lumen/instance
```

[Setup, further commands, private releases and recovery](server-updates.md).
The earlier local web interface `operator_console.py` has been removed. Desktop shortcuts
to it that were already created are not a current entry point for updates.
Manage off-site copies under **Settings → Administration → Server backup**.
See [server backup and recovery](server-recovery.md).
