# Lumen als verbundene Plattform

## Aktuelle Aufteilung (24.10.2026)

Lumen Server kann eigenständig im Browser und mit Lumen Mobile verwendet werden.
Lumen Desktop ergänzt lokale Gespräche, Dateien und Rechnerfunktionen. Die
Desktop-Starter für Notes, Projekte, Code, Inbox, Audio Studio und Vault öffnen
inzwischen gemeinsame Server-Apps; sie sind keine zweiten lokalen Fachprogramme.
Bestätigte Erinnerungen und lokale Rechnerfähigkeiten bleiben davon getrennt.

Projekte verbinden ausgewählte Quellen, Gespräche und Aufgaben. Eine globale
Arbeitsraumwahl gibt es nicht. Historische SQL-/RLS-Speicherkennungen bleiben
für Bestandsrechte erhalten, siehe [Konten und Projekte](account-resources.md).
Heutige Einzelverträge: [Notes](wissen.md), [Vault](vault-web.md),
[Drive](drive-sync.md), [Geräte](device-management.md),
[Gerätesicherung](backups.md) und [Mobile](mobile-access.md).
Server/Mobile bleiben private Entwicklung; dieser Text verspricht keinen öffentlichen Dienst.

## Historische Planung und Lieferfortschritte vom 06.10.2026

Bestätigte Produktklärung vom 06.10.2026: Lumen Server ist die gemeinsame Zentrale
für Lumen Desktops und künftige Zusammenarbeit. Web-Apps sind ein Zugang dazu;
eine Kopie aller Desktop-Funktionen im Browser ist kein Ziel. Bereits gebaute
Web-Apps und der Always-on-Harness bleiben nutzbare Bestandteile.

## Zuständigkeit

| Bereich | Server | Desktop |
|---|---|---|
| Identität / Zusammenarbeit | Konten, private/geteilte Bereiche, Geräte, Rollen und Freigaben | Lokales Benutzerprofil und bewusst gekoppelte Serveridentität |
| Notizen / Wissen | Synchronisationsstände, Revisionen, gemeinsame Bereiche und Änderungen | Native Oberfläche, lokale Kopie, Offline-Bearbeitung und Konfliktauflösung |
| Vault | Verschlüsselte Sicherungen; später separate verschlüsselte Synchronisationsstände | Schlüssel, Entsperren, Bearbeiten und lokales Zusammenführen |
| Inferenz / Agenten | Gewählter Provider oder serverlokales Modell, dauerhafte Aufträge, Budgets und Ereignisse | Native Interaktion; ausdrücklich gewählte Ausführung lokal oder über Server |
| Geräteadministration | Zielgeräte, Aufträge, Rechte, Fortschritt, Zeitpläne und Ergebnisübersicht | Prüfung und Ausführung erlaubter lokaler Fähigkeiten; Status und Ergebnisse zurückmelden |
| Browser | Zugriff auf gemeinsame Ressourcen, Assistent und Verwaltung | Kein laufender Desktop erforderlich, sofern keine lokale Gerätefähigkeit benötigt wird |

Gemeinsame Fachlogik und Protokolle werden wiederverwendet. Web, Desktop und MCP
bekommen passende Oberflächen/Adapter; keine zweite unabhängige Version jeder
Geschäftsregel. Vor einer Extraktion prüfen, ob der vorhandene Dienst bereits als
API genutzt werden kann. Keine vorsorgliche Neuaufteilung aller Repositories.

## 1. Notizen synchronisieren

Persönliche Notizen, freigegebene Team-Notizen und bestätigtes Lumen-Gedächtnis
bleiben getrennte Bereiche. Jeder synchronisierte Inhalt hat eine stabile ID,
Herkunft, Revision, Bereichsrechte und einen Löschmarker. Das ist mehr als die
bereits vorhandene einseitige Spiegelung bestätigter Erinnerungen.

Offline-Änderungen sammeln sich lokal. Beim Wiederverbinden werden sie mit der
zuletzt gesehenen Revision abgeglichen. Zwei unabhängig veränderte Fassungen
bleiben bei einem Konflikt erhalten; keine stille Überschreibung. Erstes Ziel:
zuverlässiger asynchroner Abgleich zwischen mehreren Desktops. Gleichzeitiges
Zeichen-für-Zeichen-Editieren ist eine spätere, eigenständige Funktion.

Abnahme: zwei Desktops, Offline-Änderungen, gleiche Notiz parallel verändert,
Löschung während Offlinezeit, Rechteentzug und Neustart ohne Datenverlust.

**Geliefert am 06.10.2026:** persönlicher Markdown-Notizabgleich mit eigener,
standardmäßig ausgeschalteter Gerätefähigkeit und Aktivierung im nativen Wissen.
Zwei isolierte installierte native Clients über den laufenden HTTPS-Server geprüft:
Web-/Offline-Konflikte, Löschung gegen Änderung, persistente Checkpoints und
Widerruf. Während des Abgleichs bleibt der Editor benutzbar. Team-Bereiche,
Anhänge und gemeinsames Live-Editieren bleiben offen. [Details](note-sync.md).

## 2. Vault synchronisieren und sichern

**Sicherung:** versionierte Wiederherstellungspunkte, etwa bei Verlust oder
Beschädigung. Der vorhandene Restic-/KDBX-Sicherungsweg bleibt dafür zuständig.

**Synchronisation:** denselben Tresor auf mehreren Geräten aktuell halten. Ein
eigener verschlüsselter Abgleichpfad mit Versionsprüfung ist nötig; das Backup
wird nicht zum Arbeitsstand umgedeutet. Das Masterpasswort und entschlüsselte
Tresorinhalte werden dafür nicht auf dem Server gespeichert. Bei parallelen
Änderungen werden beide verschlüsselten Fassungen aufbewahrt; Zusammenführen
findet nach lokalem Entsperren mit geprüftem Format-/Versionsvertrag statt.

**Gemeinsam genutzter Tresor:** eigene spätere Freigabe- und Schlüsselverwaltung.
Ein anderer Serverbenutzer oder Administrator erhält nicht allein durch seine
Rolle Zugriff auf persönliche Geheimnisse. Ein Browser-Passwortmanager ist dafür
keine Voraussetzung und wird nicht automatisch mitgebaut.

Abnahme: Verlust eines Geräts, Konflikt zweier Tresorfassungen, abgebrochener Upload,
Manipulation, Widerruf und Wiederherstellung einer früheren Version. Erst danach
persönliche Tresore zur Synchronisation anbieten.

**Erster manueller Ablauf geliefert am 06.10.2026:** eigener verschlüsselter
Versionsspeicher, getrennte Gerätefähigkeit `vault_sync`, native Veröffentlichung
und bewusste Übernahme vollständiger Fassungen. Konkurrenzfassungen bleiben auf
dem Server erhalten; die verdrängte lokale Fassung zusätzlich dauerhaft als
verschlüsselte Kopie. Entschlüsselung und Integritätsprüfung ausschließlich im
vorhandenen Rust-Broker. Zwei isolierte installierte Profile über echtes HTTPS
geprüft. Konservatives lokales Zusammenführen von Einträgen einschließlich neuer Ordner
ist vorhanden. Opt-in-Hintergrundtransport über den Desktop-Verbindungsdienst
sendet lokale Änderungen und empfängt neue verschlüsselte Fassungen auch bei
geschlossenem/gesperrtem Vault. Übernahme/Zusammenführen bleibt lokal manuell;
automatische Konfliktauflösung und gemeinsame Tresore bleiben offen;
die bestehenden Prerelease-/Auditgrenzen gelten weiter. [Details](vault-sync.md).

## 3. Inferenz vom Server beziehen

Lumen Desktop erhält eine einfache Ausführungswahl: auf diesem Gerät oder über
den verbundenen Server. Anbieter/Modell werden auf dem Server eingerichtet;
Providerzugangsdaten müssen nicht auf jeden Desktop kopiert werden. Der Server
kann einen Cloudanbieter oder ein von ihm erreichbares lokales Modell nutzen.
Das bedeutet nicht, dass jede Installation automatisch ein GPU-Modell hostet.

Vorhandene Auftragsübergabe wiederverwenden, um serverseitige Gespräche, Streaming,
Abbruch, Verlauf und Fehler in der nativen Oberfläche darzustellen. Ein nackter
allgemeiner Provider-Proxy ist nur dann nötig, wenn ein konkreter Clientvertrag
ihn verlangt. Ausführung und übertragene Kontexte bleiben erkennbar. Bei Ausfall
kein heimlicher Wechsel zu einem anderen Anbieter oder lokalen Geheimnissen.
Nutzerrechte, Quoten und gewählte Quellen gelten bei jedem Aufruf.

Abnahme: zwei Nutzer mit getrennten Kontexten, zwei Desktops eines Nutzers,
Streaming/Abbruch, Wiederanlauf, Serverausfall und kein Providerkey auf dem Client.

## 4. Einen oder mehrere Desktops administrieren

Geräteübersicht mit gemeldeten Fähigkeiten und Versionen. Zunächst lesende
Diagnose, dann ausdrücklich erlaubte Aktionen wie Lumen-Updates, Dienste prüfen
oder neu starten und definierte Systemaufgaben. Eine Aktion kann einzelne Geräte
oder eine bewusst gewählte Gruppe adressieren. Je Gerät eigener Status, Ergebnis,
Idempotenz-ID, Ablaufzeit und Wiederanlauf; ein Fehler startet nicht automatisch
bereits erfolgreiche Geräte erneut.

Persönlich gekoppelte Geräte und administrativ verwaltete Geräte unterscheiden.
Besitz, delegierte Administratorrolle und erlaubte Fähigkeiten werden ausdrücklich
festgelegt. Regeln können wiederkehrende Arbeiten innerhalb eines klaren Umfangs
erlauben; nicht bei jedem erlaubten Teilschritt erneut fragen. Neue Befugnisse oder
ein anderer Zielumfang benötigen eine passende Freigabe. Ein Serveradmin erhält
keine automatische Vollmacht über jeden angemeldeten Desktop.

Native System-/App-Adapter und MCP-Werkzeuge wiederverwenden. Gerätegruppen,
Update-Ringe, Diagnosepakete und Wiederholung fehlgeschlagener Ziele gehören zum
Server; lokale Ausführung und nötige Betriebssystemrechte bleiben am Agenten.
Kein beliebiger Shelltext als Ersatz für eine definierte Verwaltungsfähigkeit.

Abnahme: mehrere synthetische Geräte, eines offline, eines mit Fehler, Rechteentzug,
Doppellieferung, eingeschränkter Administrator und nachvollziehbare Teilergebnisse.

**Erster Mehrgeräte-Schritt geliefert am 06.10.2026:** bewusste Auswahl eigener
Desktops, gemeinsame lesende Diagnose mit separaten Ergebnissen, Ablaufzeiten und
idempotenten Quittungen. Gezielte Wiederholung fehlgeschlagener/abgelaufener Ziele,
ohne erfolgreiche Geräte erneut anzufragen. Bestehende native Vorschau/Freigabe
bleibt bestehen. Delegierte Verwaltung, Updates/Dienstaktionen und feste Gruppen
bleiben weitere Schritte. [Vertrag und Prüfung](device-diagnostics.md).

## Reihenfolge

1. Vorhandene Fähigkeiten und Datenhoheit gegen diese Verträge abgleichen;
   Einrichtung, Betrieb und die bereits begonnenen Prüfungen sauber abschließen.
2. Server-Inferenz als normale Desktop-Ausführung und zuverlässigen Notizabgleich
   spezifizieren und in kleinen vollständigen Abläufen liefern.
3. Verschlüsselte Tresorsynchronisation mit Konflikt-/Wiederherstellungsprüfung.
4. Geräteverwaltung für mehrere Ziele mit delegierten Rechten und festen Aktionen.
5. Gemeinsame Bereiche und weitere Zusammenarbeit aus konkreten Nutzungsszenarien
   erweitern. Echtzeit-Editing, gemeinsame Tresore und zusätzliche Web-Apps werden
   eigenständig priorisiert.

Neue Ziele ersetzen keine Sicherheits-, Lizenz-, Update- oder Restore-Abnahme.
Bestehende Features gelten durch diesen Plan weder als entfernt noch als bereits
vollständig synchronisiert. Der jeweilige Ist-Zustand steht in CAPABILITIES.md.

## Gelieferter erster Inferenz-Schritt · 06.10.2026

Native Lumen-Gespräche (auch in Files) und Lumen Search haben eine ausdrückliche
Wahl **Dieses Gerät / Lumen Server · Textgespräch**. Standard bleibt dieses Gerät.
Verwendet werden die vorhandene HTTPS-Gerätekopplung, `tasks`-Freigabe und
Serveraufträge. Keine Provider-Schlüssel, zusätzliche Modellinstallation oder
zweite Agenten-Implementierung auf dem Client.

- Nur eingegebener Text wird übertragen. Lokale Anhänge/strukturierte lokale
  Auswahl werden in diesem Schritt abgewiesen; der Entwurf bleibt bei der
  Anhangprüfung erhalten. Lokales Gedächtnis, Tresor und Arbeitsverzeichnisse
  werden nicht automatisch mitgesendet. Bereits auf dem Server bestätigte
  Erinnerungen gelten weiterhin nach dessen vorhandenen Regeln.
- Verlauf der letzten fünf Servergespräche, Folgeaufträge über `parent_id`,
  Anzeige der letzten zehn Nachrichtenpaare gemäß bestehendem Serververtrag.
  Verfügbare Zwischenstände werden alle 1,2 Sekunden abgefragt; kein neuer
  Token-Streaming-Proxy. Ältere Gespräche sind weiterhin in der Weboberfläche.
- Vor Übermittlung wird nur eine UUID als offene Quittung gespeichert. Geht die
  Antwort verloren, wird der Auftrag über diese UUID gesucht, niemals automatisch
  neu angelegt. „Serververbindung prüfen“ und „Übermittlung prüfen“ im Verlauf
  ermöglichen die Auflösung auch nach einem Neustart. Ohne Serverbestätigung
  bleibt der Status ausdrücklich unbekannt; neue Gespräche sind eine bewusste
  Nutzerentscheidung. Offene Quittungen enthalten weder Prompt noch Token.
- Abbruch vor der Bestätigung wird bis zur tatsächlichen Auftragskennung
  vorgemerkt. Schließen allein beendet keinen Serverauftrag. Ein anderes Konto
  oder eine neu gekoppelte Verbindung bekommt keine alten Gesprächskennungen.
- Desktop-Persona, lokale Werkzeugfreigaben und lokale Arbeitsweise sind im
  Servermodus deaktiviert; es gelten die Serverkonfiguration und Serverrechte.
  Der Server bietet eigene [Personas](personas.md) mit denselben Desktop-Vorlagen;
  das persönliche Serverprofil gilt auch für diese Antworten.
  Separate Hintergrundagenten und Bildschirmbegleitung bleiben lokal; für lokale
  Dateiaktionen wird weiterhin die Ausführung auf diesem Gerät benötigt.

Prüfung: neun Server-Vertragsprüfungen (inkl. Rechteentzug, fremder Nutzer,
Idempotenz und Verlauf), 17 native Regressionstests, zusätzliche englische
Widget-/QML-Prüfung. `scripts/check_native_inference_live.py` prüft die installierte
Clientfassung mit echtem HTTPS, realer Warteschlange, Ergebnisanzeige und
verspätetem Abbruch an einem anschließend entfernten Testkonto. Der Live-Resultattest
verwendet den deterministischen Sicherungsbericht und behauptet keine neue
Modellqualifikation; echte Engine-/Modellprüfungen liegen in `test_engine_live.py`.

Noch offen für die vollständige Inferenz-Abnahme: bewusste Kontext-/Dateiübernahme,
älteren Verlauf direkt im nativen Client nachladen, vollständige Integration der
serverseitigen Freigaben und Modellauswahl sowie ein kombinierter nativer Test mit
zwei Desktops und realem Modell. Notiz- und Tresorsynchronisation bleiben eigene
Arbeitspakete; dieser Anschluss synchronisiert keine Notizen oder Passwörter.

## Wake-on-LAN-Erweiterung · 06.10.2026

Offline-Geräte können nach expliziter Einrichtung über ein anderes eigenes,
eingeschaltetes Gerät im selben Netz geweckt werden. Neue standardmäßig
abgeschaltete Senderfähigkeit `wake`; fester Paketsender ohne Shellbefehle oder
freien Netzwerkzugriff. Die vorhandene HTTPS-Verbindung reicht auch mit VPS.
Versandbestätigung und erneute Zielverbindung bleiben getrennt. Kein PXE,
Betriebssystem-Reset oder automatische Wiederholung bei unklarem Ergebnis.
[Einrichtung und Vertrag](wake-on-lan.md).


## Ausbau vom 06.10.2026

- Versionsmeldungen, gespeicherte Gerätegruppen und gezielte delegierte Verwaltung
  mit festen Dienst-/Lumen-Update-Aktionen sind geliefert. Zeitpläne speichern
  die ausgewählten Ziele und geprüfte Revision, mit getrennten Quittungen.
  [Vertrag](device-management.md). Installierter Connector über echtes HTTPS
  mit rein lesender Dienstprüfung verifiziert.
- Persönlicher Notizabgleich kann nach erneuter ausdrücklicher Aktivierung über
  den Verbindungsdienst auch bei geschlossenem Wissen laufen.
- Native Servergespräche laden weitere Gesprächsseiten und ältere Nachrichten
  nach. Ausdrücklich ausgewählte UTF-8-Textdateien bis zusammen 60 KB werden als
  unveränderliche Serverdateien übergeben; lokale Pfade bleiben lokal. Binärformate
  und Bildschirmbilder sind noch nicht als Gesprächskontext angebunden.
- Die Modellwahl gilt pro Auftrag und ändert keine Serverzugangsdaten. Zusätzliche,
  standardmäßig ausgeschaltete Fähigkeit `approvals` erlaubt native Bestätigung
  konkreter Notizvorschläge; Dienstfreigaben erfordern zusätzlich `services`.
  Die bestehenden Prüfungen für Revision, Ablauf und wiederholte Bestätigung gelten.
  Die native Vorschlagsbestätigung prüft außerdem die ursprünglichen Code-Geräte-
  und Quellenrechte, aufgezeichnete Gesprächsbeiträge und noch gültige MCP-Zugänge.
  Eigene ausdrücklich bestätigte Notizrevisionen bleiben als Folgeschritte nutzbar;
  manuelle Fremdänderungen, entzogene Quellen und beendete MCP-Freigaben sperren
  die Übernahme. Die Prüfung wiederholt keinen externen Werkzeugaufruf.
  Auftragsgebundene Dienstfreigaben reservieren den bestätigten Aufruf vor dem
  HTTPS-Zugriff. Nach einem Browserabbruch wird dessen Ergebnis weiterhin
  protokolliert. Ein unklarer Schreibausgang bleibt `uncertain` und wird nicht
  automatisch wiederholt; ein noch wartender Auftrag wird genau einmal fortgesetzt.
