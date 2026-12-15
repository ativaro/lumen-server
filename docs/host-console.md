# Verwaltung am Host

Die Update-Verwaltung liegt jetzt in Lumen unter **Einstellungen → Verwaltung → Serverupdates**.
Der getrennte Rust-Dienst bleibt auch bei einem Neustart der Anwendung erreichbar:

```sh
./lumen updates status --directory /srv/lumen
./lumen updates check --directory /srv/lumen
```

[Einrichtung, weitere Befehle, private Releases und Wiederherstellung](server-updates.md).
Die frühere lokale Weboberfläche `operator_console.py` wurde entfernt. Bereits
angelegte Desktop-Verknüpfungen zu ihr sind keine aktuelle Update-Einstiegsstelle.
Die selbständige [Sicherung älterer Quellcodeinstallationen](server-recovery.md)
bleibt ein gesonderter Betreiberablauf.
