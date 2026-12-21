# Engine-Kontexte

Quellstand für OpenCode 2.4.6. Die installierte Version ist getrennt zu prüfen.

Seit 04.11.2026 sind anonyme OpenCode-Inferenzen und deren automatische Modellwahl
deaktiviert. Eingerichtete Zugänge, OpenCode mit eigenem Schlüssel und explizite
freigegebene Anbieteradressen bleiben erhalten. Das ändert keine gespeicherten
Verbindungsdaten. Engine-, Skill- und Plugin-Metadaten benötigen keine KI-Anbindung;
Die Rust-Tests in `rust/src/engine_process.rs` prüfen den Engine-Start mit einem
synthetischen Starter und sind kein Inferenznachweis. Echte Modellläufe prüft die Release-Abnahme auf
Staging mit dem synthetischen Simulator-Konto.

Für einen Werkzeugauftrag legt `rust/src/engine_process.rs` das Profil
`LUMEN_DATA/engines/<konto>/account/runtime/run-<auftrag>` mit Modus 0700 an.
Es ist die einzige Schreibwurzel der Engine. Beim Start werden `config/`,
`engine-plugins/` und `tmp/` neu angelegt. Einrichtungsproben erhalten eigene temporäre Profile. Die Konfiguration lässt nur die
gewählte Anbindung zu. Lumen liefert den Einstieg für LumenContinuity im
Profil mit. Der Start benötigt weder eine SDK-Installation noch einen Paketabruf.

Die Engine arbeitet mit `OPENCODE_DB=:memory:`. Für das Fortsetzen sichert
der Server die Sitzung verschlüsselt in `sealed-<auftrag>` neben dem Profil,
außerhalb der Schreibwurzel der Engine. Maßgeblich ist die beim Auftrag
bestätigte Sicherung (`rust/src/taskexec_engine/checkpoint.rs`). Fehlt sie
beim Fortsetzen oder lässt sie sich nicht verifizieren, endet der Versuch.
Ein Neustart mit leerer Historie könnte eine Änderung wiederholen.

Der Worker erhält wartende Profile und Sicherungen. `worker --once engines`
räumt Reste beendeter oder entfernter Aufträge auf. Ausgenommen bleiben
`queued`, `running`, `waiting_approval` und `pause_requested`.
Die Behandlung unterbrochener Werkzeuge steht in
[Gesprächsverlauf und Ausführungsbelege](agent-continuity.md).

Ein frischer, einthreadiger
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

Der explizite [native Gedächtnispfad](native-memory.md) erlaubt bereits ab ABI ≥6
ausschließlich verbundene `AF_UNIX/SOCK_STREAM`-Paare für OpenCodes interne
Skill-Unterprozesse, optional mit CLOEXEC/NONBLOCK. Normale Unix-Sockets sowie
Datagramm-/SEQPACKET-Paare bleiben gesperrt. Dies ersetzt die frühere breite
Socketpaar-Freigabe, die ABI ≥9 benötigte. Die Zustands- und Gegenstellenprüfungen
sind in `tests/test_native_pipes.py` dokumentiert; die historische Talos-Abnahme
steht unter [Server-Lernen](memory/learning.md).

TCP: eigener Listen-Port; ausgehend HTTPS-Port 443 und DNS 53, dazu der eine Port einer von der Serververwaltung freigegebenen eigenen Anbieteradresse (`http://10.0.0.5:11434` → 11434; Landlock begrenzt nach Port, nicht nach Adresse), außer die Engine läuft über das Modell-Relais des Auftrags. Andere Engine-,
API- und Datenbankports sind gesperrt. ABI ≥ 10 begrenzt zusätzlich UDP auf DNS.
Im nativen Gedächtnispfad ist zusätzlich ausschließlich der diesem Lauf zugewiesene
MCP-Port erreichbar; der Dienst prüft einen kurzlebigen, auftragsgebundenen Zugang.
Dies ist keine Domain-Allowlist: HTTPS-Ziele bleiben erreichbar. Landlock verbirgt
keine Dateimetadaten durch `stat`; daraus folgt keine Erlaubnis zum Lesen.
OpenCodes Berechtigungen beginnen mit `* = deny`. Normale Aufträge können
Lumen-Fachwerkzeuge über den serverseitigen Broker nutzen. Im nativen Pfad sind der konkrete Lumen-Skill und der auftragsgebundene
MCP-Katalog freigegeben. Beliebige Shell-/Dateisystemwerkzeuge bleiben gesperrt;
Auftrags-, Geräte- und Quellenrechte werden im Server geprüft. Höchstens vier Prozesse
je API-/Worker-Prozess, in einem Worker mit mehr als vier Auftragsplätzen
(`LUMEN_JOB_CONCURRENCY`) so viele wie Plätze; beim nächsten Zugriff werden zehn Minuten ungenutzte
Instanzen beendet. Container begrenzen CPU, Speicher und PID-Anzahl.

Start und bestätigter Prozessabbau warten außerhalb der gemeinsamen
Verwaltungssperre. Startende und noch nicht beendete Prozesse belegen weiterhin
einen der vier Plätze; derselbe Prozessschlüssel startet höchstens einmal.
`engine_trace.timing_ms` enthält Inhalts-freie Phasenzeiten des Antwortpfads.

Starter ist `lumen-backend isolate` (`rust/isolate`): Landlock, seccomp, Ressourcengrenzen und Bindung an den
startenden Prozess, danach wird er zum Zielprogramm. `server/sandbox.py` folgt denselben Regeln, wird nicht mehr
ausgeliefert und dient nur noch den Tests als Vergleich.

Prüfwege: `pytest tests/test_rust_isolate.py tests/test_sandbox.py tests/test_native_pipes.py` führt reale
Kernel-Negativtests in einem Kindprozess durch, dieselben Szenarien hinter beiden Startern; die Rust-Tests in
`rust/src/engine_process.rs` starten die Engine mit eigenem Profil und prüfen Aufräumen und Prozessende. Kein echter
Benutzerkontext, keine Provider-Anfrage. Live-Inferenz wird separat geprüft.

Quelle: [Linux Landlock UAPI](https://docs.kernel.org/userspace-api/landlock.html).
libseccomp bleibt eine unveränderte Systembibliothek unter LGPL-2.1; deren Lizenz
und Quellen werden durch das Debian-Basissystem bereitgestellt.

Historischer VM-Nachweis: Eine frische Ubuntu-26.04-VM (Kernel 7.0.0-34) meldete ABI 8. Dies ist keine erneute Abnahme des aktuellen Account-Kandidaten. [libseccomp-Regelvergleich](https://man7.org/linux/man-pages/man3/seccomp_rule_add.3.html).

## Fähigkeiten anzeigen

Unter Einstellungen → Fähigkeiten und Erweiterungen steht eine nur lesende Übersicht
von MCP-Verbindungen, zusätzlichen Plugins und Skills. `GET /api/engine/extensions`
verwendet die vorhandene Kontenidentität; private Dienstzugänge behalten ihre
Geräteprüfung. Endpunkte, Authentifizierungsheader, Plugin-Optionen und vollständige
Engine-Konfigurationen werden nicht veröffentlicht. Die bestehenden Skills des
nativen Lumen-Pfads stammen aus dessen tatsächlicher Skill-Liste. Von OpenCode
mitgelieferte, aber dort nicht erlaubte Skills sind ausdrücklich so markiert.

Die gewöhnliche isolierte Einrichtungslaufzeit liefert Plugin- und weitere
Skill-Metadaten, ohne einen Modellauftrag oder eine delegierte Dienstverbindung
anzulegen. „Eingerichtet“ bedeutet keine live geprüfte oder pauschale
Werkzeugfreigabe. Bei einem Auslesefehler bleibt die Plugin-Liste unbekannt,
statt eine falsche leere Liste zu behaupten. Die Übersicht ändert weder
Konfiguration noch Rechte und bietet keine Installation an.
