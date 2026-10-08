# Engine-Kontexte

Jeder Benutzer/Arbeitsraum startet OpenCode 1.18.34 mit eigenem HOME, Konfiguration,
Cache, temporären Dateien und Basic-Auth-Schlüssel. Ein frischer, einthreadiger
Launcher aktiviert vor `exec` Landlock und libseccomp. Keine Fallback-Ausführung
mit weitergehenden Rechten. Voraussetzung: x86_64/aarch64, Landlock ABI ≥ 6
(Schnittstelle wird direkt geprüft, nicht aus der Kernel-Versionsnummer geraten) und libseccomp.so.2. Ältere Kernel können
Vault, Files und deterministische Berichte nutzen; KI-Aufträge melden den fehlenden
Sandbox-Support. Docker-Einstellungen bleiben ohne zusätzliche Capabilities.

Lesend erlaubt: Systemprogramme/Bibliotheken, CA-Zertifikate, DNS-Konfiguration,
eigene Prozessinformationen und benötigte öffentliche CPU-/Speicherparameter.
Schreibend: ausschließlich das eigene Engine-Profil. Symlink-Ziele unterliegen
denselben Grenzen. Andere Profile, Serverdateien, PostgreSQL-Zugangsdaten und
fremde Prozessumgebungen bleiben unlesbar. Metadatenänderungen, Ptrace, SysV IPC
und io_uring sind über seccomp gesperrt. Signale bleiben innerhalb des Engine-Prozesses und seiner Kinder. Standard- und Offline-Pfade sperren Unix-Sockets und Socketpaare über seccomp vollständig, einschließlich hochgesetzter Argumentbits; beim Start werden keine solchen Deskriptoren geerbt. Damit bleiben auch auf ABI 6–8 Unix-Dateisockets unerreichbar. ABI ≥9 vermittelt sie zusätzlich in Landlock.

Der explizite [native Gedächtnispfad](native-memory.md) benötigt ABI ≥9 und erlaubt
Unix-Socketpaare für OpenCodes interne Skill-Unterprozesse. Die Erzeugung normaler
Unix-Sockets bleibt gesperrt. Landlock verhindert Zugriffe auf benannte Sockets
außerhalb des eigenen Profils und abstrakte Sockets außerhalb der Sandbox,
einschließlich Datagrammversand über verbundene Socketpaare und aus Kindprozessen.

TCP: eigener Listen-Port; ausgehend HTTPS-Port 443 und DNS 53. Andere Engine-,
API- und Datenbankports sind gesperrt. ABI ≥ 10 begrenzt zusätzlich UDP auf DNS.
Im nativen Gedächtnispfad ist zusätzlich ausschließlich der diesem Lauf zugewiesene
MCP-Port erreichbar; der Dienst prüft einen kurzlebigen, auftragsgebundenen Zugang.
Dies ist keine Domain-Allowlist: HTTPS-Ziele bleiben erreichbar. Landlock verbirgt
keine Dateimetadaten durch `stat`; daraus folgt keine Erlaubnis zum Lesen.
KI-Werkzeuge bleiben zusätzlich standardmäßig gesperrt. Höchstens vier Prozesse
je API-/Worker-Prozess; beim nächsten Zugriff werden zehn Minuten ungenutzte
Instanzen beendet. Container begrenzen CPU, Speicher und PID-Anzahl.

Prüfung: `pytest tests/test_sandbox.py` führt reale Kernel-Negativtests in einem
Kindprozess durch. `python -m scripts.check_engine_isolation` startet zwei echte
gepinnten Engines und prüft fremde Session-IDs und Authentifizierung. Kein echter
Benutzerkontext, keine Provider-Anfrage. Live-Inferenz wird separat geprüft.

Quelle: [Linux Landlock UAPI](https://docs.kernel.org/userspace-api/landlock.html).
libseccomp bleibt eine unveränderte Systembibliothek unter LGPL-2.1; deren Lizenz
und Quellen werden durch das Debian-Basissystem bereitgestellt.

Frische Ubuntu-26.04-VM (Kernel 7.0.0-34) meldete ABI 8: deshalb seccomp-Sperre für Unix-Sockets statt Voraussetzung einer nur auf dem Entwicklungsrechner vorhandenen neueren ABI. [libseccomp-Regelvergleich](https://man7.org/linux/man-pages/man3/seccomp_rule_add.3.html).
