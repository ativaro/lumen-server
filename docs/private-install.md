# Lumen Server privat installieren

> Dieser Weg setzt ein privates Paketangebot voraus (Konto, Lesetoken und Container-Registry), das noch nicht öffentlich ist. Für alle anderen gilt `./lumen install --build` ([Installation im README](../README.md#selbst-bauen-und-mit-einem-befehl-starten)).

Dieser Download ist für den Betreiber und eingeladene Tester mit einer eigenen
Serverinstallation. Wer nur einen bestehenden Lumen Server verwendet, braucht
lediglich dessen Webadresse und eine Einladung für ein Lumen-Konto.

Der unten fest gepinnte Erstinstaller gehört zum Paketstand vom 24.10.2026.
Er enthält den neuen Rust-Updater noch nicht. Für dessen Quellstand derzeit
`./lumen install --build` und anschließend die
[Update-Einrichtung](server-updates.md) verwenden. Neue quellfreie Pakete werden
mit Updater-Image und signierten Release-Metadaten erzeugt; ihre Veröffentlichung
ist ein eigener Schritt. Die alte Prüfsumme nicht auf ein neues Paket anwenden.

## Zugang vorbereiten

Der Zielhost benötigt Linux x86_64, eine laufende Docker Engine mit Compose,
Bash, curl und die üblichen GNU-Kommandozeilenwerkzeuge. Kernel/AVX2 und Speicher:
[Voraussetzungen](../README.md#vorgebautes-containerpaket-noch-nicht-öffentlich-angeboten).
Docker wird in diesem Schritt noch nicht automatisch installiert.

Der Betreiber gibt dem **persönlichen Forgejo-Konto** Leserechte auf
`ativaro/lumen-server` sowie auf die privaten Containerpakete der Organisation
`lumen`. Repo-Zugriff allein reicht für die Registry nicht. Die derzeitige
Organisationsmitgliedschaft gewährt Zugriff auf deren private Pakete; nur
persönlich eingeladene Tester hinzufügen, keine Administratorrolle vergeben.

Erstelle unter [Forgejo → Einstellungen → Anwendungen](https://git.example.com/user/settings/applications)
einen eigenen Zugangstoken mit **`read:repository` und `read:package`**. Die
Auswahl muss private Ressourcen einschließen; ein auf ein einzelnes Repository
beschränkter Token unterstützt die Paketberechtigung nicht. Token nicht teilen.
`git.example.com` muss vom Zielhost erreichbar und dessen HTTPS-Zertifikat vertraut sein.

## Eine Zeile starten

Diesen vollständigen Befehl in ein Terminal auf dem Zielhost kopieren. Er fragt
einmal nach Forgejo-Benutzer und verborgenem Lesetoken. Es folgen Webadresse,
Datenordner und optional die E-Mail für ein öffentliches Zertifikat.

```bash
bash -c 'set +x; set +v; set -euo pipefail; umask 077; export -n u p; t=$(mktemp -d); trap '\''rm -rf -- "$t"'\'' EXIT; trap '\''exit 130'\'' INT; trap '\''exit 143'\'' TERM HUP; read -rp "Forgejo-Benutzer: " u </dev/tty; read -rsp "Forgejo-Lesetoken: " p </dev/tty; printf "\n" >/dev/tty; [[ $u =~ ^[[:alnum:]_.-]+$ && $p =~ ^[[:alnum:]]{16,256}$ ]]; printf "%s\n%s\n" "$u" "$p" >"$t/auth"; printf "user = \"%s:%s\"\n" "$u" "$p" >"$t/curl.conf"; unset u p; curl --disable --config "$t/curl.conf" --fail --silent --show-error --proto =https --connect-timeout 15 --max-time 120 --max-filesize 262144 --output "$t/install.sh" https://git.example.com/ativaro/lumen-server/releases/download/private-installer-20261024/install.sh; printf "%s  %s\n" faeb6ab1f0b6316957481580bbeb1542a9ce7e0949d673e2bd9231ea578d2380 "$t/install.sh" | sha256sum --check --status; bash "$t/install.sh" --auth-file "$t/auth"'
```

Die Einzeile lädt ausschließlich den festgelegten privaten Installer und prüft
seinen hier fest hinterlegten SHA-256-Wert. Dieser lädt und prüft das feste
Containerpaket. Zugangsdaten stehen weder im eingefügten Befehl noch in einer
Prozessargumentliste. Downloads und Registry-Anmeldung liegen nur in einem privaten
temporären Ordner und werden bei normalem Ende oder Abbruch entfernt. Die eigene
Docker-Anmeldung bleibt unverändert.

Nach dem Start den ausgegebenen **privaten Einrichtungslink** öffnen: Administratorkonto
anlegen, KI und Speicher einrichten und weitere Geräte oder Nutzer verbinden.
Bei lokalem HTTPS zuerst das öffentliche Zertifikat exportieren und vertrauen;
[Zertifikate und Webadresse](../deploy/container/README.md#von-anderen-geräten-erreichbar-machen).
Für einen entfernten Server muss die gewählte Webadresse auf diesen zeigen und
über den gewünschten HTTPS-Port erreichbar sein. `localhost` ist nur lokal erreichbar.

## Daten und Verwaltung

Ohne eigene Pfadangabe liegen Programme unter
`~/.local/share/lumen-server/releases/` und Daten unter
`~/.local/share/lumen-server/instance/` (bei gesetztem `XDG_DATA_HOME` darunter).
Der ausgegebene Starter kennt den gewählten Datenordner:

```sh
~/.local/share/lumen-server/lumen status
~/.local/share/lumen-server/lumen logs
~/.local/share/lumen-server/lumen stop
~/.local/share/lumen-server/lumen start
~/.local/share/lumen-server/lumen certificate > lumen-server-ca.crt
```

Dieselbe Einzeile kann nach einem abgebrochenen Versuch erneut gestartet werden.
Sie ersetzt keine Daten und lehnt veränderte vorhandene Paketdateien ab. Dieser
feste Download installiert dieselbe Version; er ist kein Updatebefehl. Vorhandene
Quellcodeinstallationen werden nicht automatisch migriert. [Selbst bauen](../README.md#selbst-bauen-und-mit-einem-befehl-starten).

Für automatisierte Tests akzeptiert `install.sh --auth-file /privater/pfad`
eine eigene Datei (Modus 600 oder 400) mit genau zwei Zeilen: Benutzer und Token.
Die Datei wird vom Aufrufer verwaltet und deshalb nicht durch den Installer gelöscht.
Weitere Optionen: `--origin`, `--directory`, `--bind`, `--name`, `--email`.

## Festgelegter Stand

- Privater Release: `private-installer-20261024`
- Installer-SHA-256: `faeb6ab1f0b6316957481580bbeb1542a9ce7e0949d673e2bd9231ea578d2380`
- Containerpaket: `lumen-server-cf2ee4f56ecb.tar.gz`
- Paket-SHA-256: `75601ecc51d3e8562288a937127e9cf732442dc56e99c55858f08267d6074826`
- Anwendung aus geprüftem Containerstand: `cf2ee4f56ecb2c14d7313654047dd0eb30e850df`

Der Quellcode des Servers ist öffentlich. Die hier genannten Containerpakete und die zugehörige
Registry sind es nicht.
