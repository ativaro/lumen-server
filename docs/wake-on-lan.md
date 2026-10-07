# Geräte per Wake-on-LAN aufwecken

**Geräte → Fähigkeiten verwalten:** Auf einem eingeschalteten Desktop im selben
LAN sowohl **Übergaben an diesen Desktop** als auch **Geräte im lokalen Netzwerk
aufwecken** erlauben. Die neue Fähigkeit ist standardmäßig aus. Dieser Desktop
benötigt den aktuellen Lumen-Verbindungsdienst; sein Fenster muss nicht offen sein.

Beim Zielgerät **Wake-on-LAN einrichten** öffnen: sendendes Gerät, Ethernet-MAC
und Broadcast-Adresse seines lokalen Netzwerks hinterlegen. Anschließend steht
**Gerät aufwecken** bereit. Die Netzwerkadresse hängt vom tatsächlichen Subnetz ab;
`192.168.1.255` ist nur ein Beispiel für `192.168.1.0/24`.

Wake-on-LAN muss vom Ziel unterstützt und in Firmware sowie Betriebssystem
aktiviert sein. Geräte ohne Strom oder ohne entsprechende Netzwerkkartenunterstützung
lassen sich so nicht starten. WLAN benötigt eigene Hardware-/Treiberunterstützung.
Das ist kein PXE-Neustart und kein Ersatz für die Fernsteuerung eines hängenden
Betriebssystems auf einem bereits eingeschalteten Gerät.

Ein VPS muss das private LAN nicht direkt erreichen: der gekoppelte Sender holt
den Auftrag über die bestehende ausgehende HTTPS-Verbindung und sendet lokal.
Keine UDP-Portfreigabe ins Internet, kein Docker-Host-Netzwerk erforderlich. Ohne
passendes eingeschaltetes sendendes Gerät ist diese Funktion nicht verfügbar.

## Verhalten und Grenzen

- Eigene gekoppelte Ziel-/Sendergeräte; kein Zugriff auf Geräte fremder Nutzer,
  auch nicht allein aufgrund der Serveradministratorrolle.
- Sender benötigt `desktop` und die ausdrücklich erteilte Fähigkeit `wake`.
  Das konfigurierte Ziel darf nicht der Sender selbst sein. Vor jeder neuen
  Anfrage muss der Sender innerhalb der letzten 90 Sekunden verbunden gewesen sein.
- Fester Auftrag: 102 Byte Magic Packet, UDP Port 9, mit gültiger Unicast-MAC.
  Der lokale Dienst verifiziert mit `ip -j -4 addr show up`, dass die Broadcast-
  Adresse genau einem direkt verbundenen IPv4-Netz/Quelladresse zuzuordnen ist,
  und bindet den Socket daran. Keine URLs, DNS-Auflösung, Shelltexte oder frei
  wählbaren Ports/Paketdaten. Kein zusätzliches Python-Paket erforderlich.
- Konfiguration und Rechte werden erneut vor dem Versand geprüft. Entfernen oder
  Ändern der Konfiguration macht offene Aufträge ungültig. Bereits versendete Pakete
  können nicht zurückgerufen werden.
- UUID-Quittung, fünf Minuten Ablaufzeit, maximal ein neuer Versuch je Ziel in
  30 Sekunden und bestehende Grenze von fünf offenen Anfragen je Sender. Die
  lokale Quittung wird vor Ausführung gespeichert. Antwortverlust/Absturz startet
  keinen automatischen Wiederholungsversuch; ein solcher Ausgang bleibt unbestätigt.
- „Wecksignal gesendet“ bedeutet nur erfolgreichen lokalen Versand. Erst eine
  erneute authentifizierte Zielverbindung ergibt „Gerät wieder verbunden“.
  Ein manuell erneut gestarteter Versuch ist eine neue bewusste Aktion.

Migration 043 erweitert die vorhandenen Geräte-/Desktop-Auftragsdaten. Sie ist
additiv; vor Rollback auf alte Clients `wake` entziehen/offene Weckaufträge auslaufen
lassen, da alte Clients diesen neuen festen Auftrag nicht kennen. Einstellungen
werden nicht automatisch aktiviert; keine persönlichen MAC-Adressen erfasst.

Prüfungen: API-Isolation/Rechte/Widerruf, Konfigurationswechsel, Offline-Sender,
Quittungen, Paketbytes, Port/Quellbindung und Netzwerkgrenzen; kein zweites Paket
bei verlorener Abschlussantwort. Browser: Einrichtung, Senden, Quittung, Entfernen,
DE/EN und 390/768/1440 px. HTTPS-Livetest nutzt installierten Connector mit temporären
Konten; ausschließlich Paketversand ist ersetzt. Tatsächliches Aufwecken eines
physischen Geräts bleibt ein hardwareabhängiger Test nach persönlicher Einrichtung.

Referenzen: [NetworkManager Wake-on-LAN](https://networkmanager.dev/docs/api/latest/settings-802-3-ethernet.html),
[Linux-Geräte und Aufweckfähigkeit](https://cdn.kernel.org/doc/html/latest/driver-api/pm/devices.html).

Installationsabnahme: 16 betroffene API-/Connector-Regressionsprüfungen und die
Browserprüfung bestanden. Echter HTTPS-Auftrag mit installierter Connector-Datei,
synthetischem Ziel und Sender, idempotenter Quittung, einmaligem abgefangenem
Paketversand, Abschluss und entzogener Konfiguration bestanden. API- und Web-
Quell-/Bundlehashes stimmen überein. Connector-Kopien vor Update verglichen und
gesichert; keine persönliche Freigabe oder Weckkonfiguration automatisch angelegt.
