# Administration on the host

Update management is now in Lumen under **Settings → Administration → Server updates**.
The separate Rust service stays reachable even when the application restarts:

```sh
./lumen updates status --directory /srv/lumen
./lumen updates check --directory /srv/lumen
```

[Setup, further commands, private releases and recovery](server-updates.md).
The earlier local web interface `operator_console.py` has been removed. Desktop shortcuts
to it that were already created are not a current entry point for updates.
The independent [backup of older source installations](server-recovery.md)
remains a separate operator procedure.
