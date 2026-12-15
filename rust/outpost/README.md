# lumen-outpost – Außenposten

Ein kleines Lumen-Programm für einen Standort in einem anderen Netz. Es baut von sich aus eine ausgehende
HTTPS-Verbindung zu deinem Lumen-Server auf; am Standort wird kein Port geöffnet. Lumen erreicht darüber
die Systeme dort mit denselben Zeilen und Grenzen wie direkt: lesen mit einer freigegebenen Aufgabe oder
einem Lesezugang, ändern nur mit der Erlaubnis für genau diesen Plan.

Der Außenposten führt nur aus, was der Server schickt, und prüft selbst: eine ändernde Zeile nur zusammen
mit dem Plan, den jemand erlaubt hat, und nur wenn der Hash des Plans zu genau diesen Schritten passt.
Das fängt Fehler des Servers ab; wer den Server beherrscht, beherrscht auch den Außenposten. Er speichert
nichts außer seinen eigenen Schlüsseln. Widerrufst du ihn in Lumen, nimmt der Server ihn nicht mehr an und
er beendet sich; ein Befehl, der gerade läuft, wird nicht abgebrochen. Der Token ist sein Zugang: Wer ihn
hat, bekommt seine Aufträge. Halte den Ordner geheim.

## Woher das Programm kommt

Eine Datei je Architektur, statisch gebaut, ohne Installation. Sie liegt im Abbild der Code-Laufzeit deines
Lumen-Servers unter `/usr/local/lib/lumen/outpost/x86_64/lumen-outpost` (oder `aarch64`); kopiere sie von
dort an den Standort. Die Lizenzhinweise der enthaltenen Bibliotheken liegen im selben Abbild unter
`/app/licenses/outpost`. Aus dem Quelltext baust du sie mit
`cargo build --release --locked --manifest-path rust/outpost/Cargo.toml`.

## Einrichten

Voraussetzung am Rechner des Standorts: Linux (x86_64 oder aarch64), OpenSSH-Client (`ssh`, `ssh-keygen`),
ausgehend HTTPS zum Lumen-Server und SSH zu den Systemen.

1. In Lumen: Infrastruktur → Regeln → Außenposten → „Außenposten anlegen“. Lumen zeigt einmal den Inhalt
   von `outpost.json` und den Schlüssel `token`.
2. Am Standort, als eigenes Konto ohne besondere Rechte:

   ```sh
   install -d -m 700 ~/.lumen-outpost
   # outpost.json und token mit dem Inhalt aus Lumen anlegen, beide nur für dieses Konto lesbar:
   chmod 600 ~/.lumen-outpost/outpost.json ~/.lumen-outpost/token
   ./lumen-outpost ~/.lumen-outpost
   ```

   Beim ersten Start legt das Programm seinen SSH-Schlüssel `id_ed25519` an und meldet sich. Lumen zeigt
   danach unter Außenposten „verbunden“ und den öffentlichen Schlüssel.
3. Den öffentlichen Schlüssel auf jedem System am Standort beim SSH-Konto für Lumen eintragen
   (`~/.ssh/authorized_keys`), wie Lumen es beim Eintragen des Systems zeigt.
4. Dauerhaft betreiben, zum Beispiel als systemd-Dienst des Kontos mit `Restart=on-failure` und
   `RestartPreventExitStatus=3` (widerrufen: nicht neu starten).

## Widerrufen

In Lumen „Widerrufen“: Der Server nimmt den Schlüssel sofort nicht mehr an, das Programm beendet sich mit
Code 3. Danach den öffentlichen Schlüssel von den Systemen entfernen und den Ordner löschen.
