# Lumen Infrastruktur

Stand: Bauschritt 4 vom 23.11.2026, mit dem Dialog „System hinzufügen“ in einem Zug, und dem
**Lesezugang** vom 25.11.2026 (Block 1b, Abschnitt „Lesezugang“) und dem **Plan ohne Aufgabe** vom
26.11.2026 (Block 1c, Abschnitt „Ändern mit Erlaubnis“: eine Änderung braucht genau eine Erlaubnis, die zum gezeigten
Plan gehört). Lumen liest;
**ändern kann es nur, wenn der Besitzer es je Ausführung ausdrücklich erlaubt**, an Systemen, die er
dafür freigeschaltet hat. Bauschritt 1 brachte Systeme über Remote-MCP-Verbindungen, Schritt 2 Systeme über SSH, je System
eine Notes-Sammlung und Aufgaben, die der Besitzer freigibt. Schritt 3 öffnet SSH für alle
Konten zu Zielen, die die Serververwaltung freigegeben hat, und bringt die Web-Schnittstelle
(HTTP-API) als dritten Zugriffsweg. Schritt 4 bringt ändernde Befehle und Aufrufe: Lumen schlägt
vor, der Besitzer erlaubt es im Browser.

Die App dient dazu, fremde IT-Systeme im Blick zu behalten: Virtualisierung, Speicher,
Firewall, Switches, Server, Cloud. Sie ist nicht für Lumens eigene Umgebung da; „Lumen
System“ bleibt unverändert. Der Code kennt keinen Hersteller und keine Schwellenwerte. Wie
Stabilität, Performance und Sicherheit eines Systems stehen, stuft das Modell nach dem Maßstab des
Besitzers ein; gebaut sind nur Regeln und Werkzeuge.

## Bedienung

Die App steht in der App-Navigation des Servers direkt hinter „Code & Automation“
(`?app=infrastructure`); ab 1920 Pixel Fensterbreite ist sie in der Leiste zu sehen, darunter
unter „Alle Apps“ oder solange sie die geöffnete App ist. Kopf, die fünf Ansichten und
die beiden Spalten haben feste Maße: Ein Wechsel der Ansicht tauscht den Inhalt der linken Spalte,
lange Inhalte rollen in ihrer Spalte. Die Seite zeigt zuerst das Wenige, das zählt; Einzelheiten
klappen auf Wunsch auf.

- **Heute:** „Braucht dich“ (Vorschläge, die auf deine Erlaubnis warten; Befunde der Stufe „Wichtig“ und
  „Hinweis“ mit System und Zustand, ein Klick öffnet die Seite des Systems oder Bausteins bei diesem Zustand; eine Zeile je
  Aufgabe, die auf deine Freigabe wartet und deren Freigabe etwas bewirkt, sie führt zu
  „Aufgaben“; nicht genannt werden lesende Aufgaben eines Systems mit Lesezugang und keine Aufgabe
  eines Systems, dessen einziger Zugang ein Lesezugang ist), „Steht an“ (Fristen, die
  abgelaufen sind oder in 60 Tagen enden, und die vorgelegten Pläne; „Alle Fristen“ klappt die
  ganze Liste nach Datum auf) und „Bereiche“: eine Zeile mit den neun Bereichen, je mit Zeichen
  und Zahl. Der Reiter trägt die Zahl dessen, was dich braucht. Ein Plan öffnet sich an Ort und
  Stelle: Dauer, Risiko, Rückweg, Schritte (jeweils „liest nur“ oder „ändert“) und Quellen; er
  wird nur angezeigt und lässt sich entfernen.
- **Bestand:** links die Bereiche (Alles, Compute, Storage, Netzwerk, Sicherheit, Dienste,
  Sicherung, Arbeitsplätze, Umgebung, Cloud) mit der Zahl ihrer Bausteine, daneben die Liste mit
  Name (Art und Standort darunter), Betrieb, Stabilität, Performance und Sicherheit, zu je 50, mit
  Suche und „Nur Auffälliges“ (ein Zustand „Hinweis“ oder „Wichtig“). Ein Baustein steht
  in dem Bereich, für den er da ist (siehe „Bestand“ unten); die eingetragenen Systeme stehen
  selbst in der Liste. Ein Klick öffnet die Seite des Systems oder des Bausteins (siehe „Drei
  Zustände, Systemseite und Einstellungen“). Unter der Liste klappen die Befunde und die eingelesenen
  Fakten des Bereichs auf, mit System, Zustand, Zeit und Quellen.
  „System hinzufügen“ ist ein Dialog mit fester Größe: Adresse eingeben, Lumen sieht nach, was
  dort antwortet (nächster Abschnitt), Zugang, Kennenlernen. Er trägt ein System über SSH oder
  über seine Web-Schnittstelle ein; eine vorhandene persönliche
  [Remote-MCP-Verbindung](remote-mcp.md) ist der zweite Eingang. Name (vorgeschlagen aus der
  Adresse), Art und Standort lassen sich anpassen. Ein Passwort gibt man nirgends ein; für eine
  Web-Schnittstelle fügt man den Token eines Lesekontos ein oder wählt einen vorhandenen
  [Dienstzugang](service-access.md) zu diesem Ziel. „Als Lesezugang eintragen“ macht den Zugang zum
  Lesezugang: Dann gibt es keine erste Aufgabe zum Freigeben, und Lumen prüft das System gleich
  nach dem Verbinden zum ersten Mal (siehe „Lesezugang“). Höchstens 50 Systeme, jeder Name einmal. Entfernen
  (in den Einstellungen des Systems, mit eingetipptem Namen) löscht den Eintrag mit Befunden,
  Plänen, Freigaben und dem SSH-Schlüssel; die Verbindung und die Notizen bleiben.
- **Aufgaben:** Eine Aufgabe ist eine Liste von Befehlen, die der Besitzer für ein System
  freigegeben hat; derselbe Name auf mehreren Systemen ist eine Aufgabe. Die Zeile nennt, ob sie nur liest oder ändert und auf wie vielen
  Systemen es sie gibt. Aufgeklappt stehen die Systeme mit dem Stand ihrer Aufgabe; wählbar sind
  die mit freigegebener Aufgabe und offenem Zugang. „Ausführen auf n Systemen“ startet einen
  Auftrag (`kind:"guide"`), so oft man will: Lesende Zeilen führt Lumen aus, Änderndes schlägt es
  vor und wartet auf die Erlaubnis. Aufgaben, die noch nirgends freigegeben sind, stehen darunter unter
  „Wartet auf deine Freigabe“. „Neue Aufgabe“ lässt Lumen eine Aufgabe für die gewählten Systeme
  entwerfen (`kind:"draft"`): entweder aus einer **Vorlage** (17 fertige Aufgaben, nach üblichem
  Rhythmus geordnet: Morgenrunde, Backups gelaufen?, Speicher gesund?, Cluster gesund?, Offene
  Updates, Zertifikate, Auffälliges im Log, Firmware-Stand, Wachstum, Patchen, Aufräumen, Snapshot
  vor Änderung, Zertifikat erneuern, Rücksicherung testen, Zugänge prüfen, Offene Ports,
  Konfiguration sichern) oder frei beschrieben. Eine Vorlage ist nur Name, Ziel, „liest“ oder
  „ändert“, üblicher Rhythmus und ein Anhalt in Worten (`TEMPLATES` in `infrastructure.rs`); die
  Zeilen je System findet Lumen beim Entwerfen in der Doku des Herstellers, und sie gelten erst nach
  der Freigabe. Den Rhythmus setzt man danach selbst. **Zeitplan:** Neben „Ausführen“ wählt man „Nur von Hand“, „Täglich um
  7 Uhr“, „Montags um 7 Uhr“ oder „Am 1. des Monats um 7 Uhr“ (Zeitzone des Browsers). Der Zeitplan
  gilt für die gerade gewählten Systeme; andere Systeme wählen verschiebt ihn, „Nur von Hand“ oder
  kein gewähltes System nimmt ihn weg. Darunter stehen der nächste und der letzte Lauf; „Letzten
  Lauf ansehen“ zeigt ihn in der Lumen-Spalte. Zur Zeit startet die Uhr denselben Auftrag wie der
  Knopf: Lesendes läuft, Änderndes wartet als Vorschlag auf deine Erlaubnis. Für eine einzelne Änderung
  braucht es keine Aufgabe (siehe „Ändern mit Erlaubnis“); Aufgaben sind für benannte, wiederkehrende und
  geplante Abläufe da und für die Aktionen am Baustein („Steuern“, „Bereitstellen“).
- **Verlauf:** Vorschläge und was aus ihnen wurde, das Protokoll der Aufrufe aus den Gesprächen
  der App, einschließlich abgelehnter, und zum Aufklappen die gelesenen Doku-Seiten.
- **Regeln:** was Lumen darf, der Stand des Not-Aus, die festen Regeln zum Aufklappen und je
  System die Zahl der lesenden und ändernden Befehle, Aufrufe oder Werkzeuge.
- **Kopfzeile:** „Not-Aus“ hält alles Ändernde an (siehe unten). Wartet ein Vorschlag, steht er
  unter „Heute“ und auf der Seite des Systems, beim Befund, den er behebt; ein Klick zeigt die Vorschau. „Mit Lumen
  besprechen“ öffnet die Lumen-Spalte bei der Frage; in schmalen Fenstern ist das ihr Zugang.
- **Lumen-Spalte:** „Jetzt prüfen“ in der Kopfzeile startet eine Zustandsprüfung aller Systeme, darunter Fragen an Lumen. Beides
  sind gewöhnliche Lumen-Aufträge mit Arbeitsschritten; sie stehen auch unter den Gesprächen. Was mehrere Systeme angeht
  (Prüfung aller Systeme oder einer Gruppe, Patchen, eine Aufgabe auf mehreren Systemen, ein Zeitplan), ist ein Auftrag,
  dessen Text die Systeme nennt; Lumen arbeitet sie in diesem einen Lauf nacheinander ab. Die Kopfzeile sagt
  „Prüfung läuft …“, die Lumen-Spalte zeigt den Lauf.

Es gibt keinen Probelauf, kein Wartungsfenster, kein eigenständiges Ausführen ohne Erlaubnis (Vertrauen je
Aufgabe), keine Gegenprüfung, kein „Ich mache es selbst“, kein Ausführen ganzer Pläne in einem
Zug, keinen SSH-Schlüssel aus dem Vault und keine Prognose. Die Oberfläche zeigt dafür nichts an.
Was seit einem Zeitpunkt lief, liefert `lumen_news_since` (Abschnitt „In `lumen_news_since`“).

## Drei Zustände, Systemseite und Einstellungen

Seit dem 25.11.2026 nach dem freigegebenen Entwurf „Systemseite mit drei Zuständen“
(lokaler Entwurf, nicht im Repository).

**Drei Zustände.** Jedes System und jeder Baustein hat **Stabilität** (läuft es und hält es seine
Daten: Ausfälle, Fehler, Abstürze, Sicherungen), **Performance** (ist Luft da: Last, Arbeitsspeicher,
Platz, Wartezeiten) und **Sicherheit** (Updates, Anmeldungen, was nach außen offen ist, Zertifikate),
je **In Ordnung**, **Hinweis**, **Wichtig** oder **Unbekannt** – Zeichen und Wort, nie nur Farbe
(●, ▲, ◆, ○). Einen einzelnen „Zustand“ gibt es nicht mehr. Lumen stuft beim Prüfen nach dem
**Maßstab** des Systems ein und hält je Zustand einen Satz und die Messwerte fest, auf denen er
beruht; jeder Befund gehört zu genau einem der drei, auch Befunde „In Ordnung“ („Alle 9 Dienste
laufen“), damit sichtbar ist, was angesehen wurde. Zuordnung und Einstufung trifft Lumen, kein
fester Code. **Unbekannt ist ein echter Wert:** Was nicht gelesen wurde, ist unbekannt. Ein
Baustein, den Lumen nur über sein tragendes System kennt, hat keine eigene Sicherheit: Sie bleibt
unbekannt, bis er selbst als System erfasst ist; dann zeigt die App die Sicherheit dieses Systems
(gleicher Name). Ein gestoppter Baustein wird nicht gemessen: Seine Performance ist unbekannt.
Beides setzt der Server fest, gleich was festgehalten wurde.

**Maßstab.** Je System ein Satz je Zustand in den Worten des Besitzers, mit Vorgaben
(`infrastructure_settings::STANDARD`), änderbar unter Einstellungen → Prüfung; leer stellt die
Vorgabe wieder her. Er steht im Regeltext beim System und gilt ab der nächsten Prüfung; auf der
Systemseite steht er unter dem gewählten Zustand.

**Systemseite.** Pfad „Bestand › System“, Kopf mit Art, Standort und erkanntem Produkt, „Geprüft …,
wieder …“ (der Zeitplan der Aufgabe „Zustand prüfen“), „Jetzt prüfen“ (prüft nur dieses System,
`kind:"check"` mit `system_id`) und „Einstellungen“. Darunter die drei Zustände als Reiter (der
dringendste ist gewählt, Pfeiltasten wechseln), links die Messwerte, rechts die Befunde mit
„Beheben …“ beziehungsweise „Plan ansehen …“ direkt am Befund, unten der Maßstab. Steht das System
auf „nur lesen“, ist gesperrt oder der Not-Aus an, sind die Knöpfe aus und ein Satz führt in die
Einstellungen. Dann „Darunter“: die Bausteine als dieselbe Tabelle wie im Bestand (Betrieb, drei
Zustände, Aktionen aus Runde 1 und 2, Auswahl mehrerer), „Neu einlesen“; daneben „Speicher“ (was
das System als Dienst bereitstellt), „Aufgaben“ (mit Freigabestand, „Neue Aufgabe“) und „Letzte
Änderungen“. Zugang, Host-Schlüssel und „System entfernen“ stehen nicht mehr auf der Seite. Ein
System von vor der einen Sammlung zeigt einen kurzen Hinweis mit „Neu einrichten“.

**Seite eines Bausteins.** Pfad „Bestand › System › Baustein“, die passenden Aktionen im Kopf,
dieselben drei Zustände (Maßstab des tragenden Systems), „Kann Lumen hier noch nicht“, Frist und
Zusammenhänge. Ein Baustein hat keine eigenen Einstellungen.

**Einstellungen** (eigene Ansicht, fünf Bereiche):
- **Zugang:** der **Lesezugang** („Lesezugang hinzufügen …“ mit einem zweiten Konto oder Dienstzugang,
  oder „Der Zugang oben kann nur lesen“; „Entfernen“); über SSH Benutzer, Adresse und Port ändern („Speichern und prüfen“), „Schlüssel
  erneuern …“ (neuer Schlüssel, „Befehl kopieren“, „Eingetragen, jetzt prüfen“), Host-Schlüssel
  „Neu festhalten …“ (nur mit „Stimmt überein, übernehmen“ nach dem Vergleich am System), „Zugang
  prüfen“ und Sperren/Entsperren. Über die Web-Schnittstelle der Dienstzugang (geändert unter
  Einstellungen → Dienstzugänge), das Zertifikat „Neu festhalten …“, „Zugang prüfen“ und Sperren;
  über MCP die Verbindung.
- **Was Lumen darf:** „Nur lesen“ oder „Mit Erlaubnis ändern“, darunter „Ohne Rückfrage“: die Zeilen, die
  die Person im Voraus erlaubt hat und die ohne neue Erlaubnis laufen, je mit „Zurücknehmen“ (und „Wieder erlauben“, wenn sie ruht).
  Leer: „Nichts. Jede Änderung braucht deine Erlaubnis.“
- **Prüfung:** wie oft Lumen nachsieht – der Zeitplan der Aufgabe „Zustand prüfen“ (gibt es erst,
  wenn sie für das System freigegeben ist; ein Zeitplan gilt je Aufgabe für alle ihre Systeme) –,
  die Mitteilung („Wichtig zeitnah, Hinweise in der täglichen Zusammenfassung“ als Vorgabe, „Alles in
  der täglichen Zusammenfassung“, „Nur in Lumen“) und der Maßstab.
- **Allgemein:** Name (nicht änderbar: er steht in der Notiz und den Abschnitten der Aufgaben),
  Standort, Art, Produkt mit „Neu kennenlernen“, die Notiz des Systems in Notes.
- **Entfernen:** mit eingetipptem Namen.

**Vertrauensgrenzen.** Zugang ändern, Schlüssel erneuern und Host-Schlüssel oder Zertifikat neu
festhalten geht nur durch die Person im Browser (`guides::person`), nie durch ein Gerät oder das
Modell. Über SSH legt der Server dafür einen wartenden Zugang in der Code-Laufzeit an (mit dem
bisherigen Schlüssel oder einem neuen) und meldet sich damit an (nur der leere Befehl `true`).
Erst nach bestandener Anmeldung nutzt das System den neuen Zugang, und erst dann wird der alte
gelöscht; scheitert sie, bleibt alles, wie es war. Ein neuer Schlüssel geht nur an ein System, das
den festgehaltenen Host-Schlüssel zeigt; einen anderen Host-Schlüssel übernimmt der Server nur mit
dem Fingerabdruck, den die Person verglichen und zurückgeschickt hat. Ein Gruppenschlüssel bleibt
bei Adresse oder Host-Schlüssel erhalten; „Schlüssel erneuern“ gibt dem System einen eigenen.

**Befunde von vor den drei Zuständen** haben keinen Zustand. Sie stehen auf der Systemseite unter
„Aus einer Prüfung vor den drei Zuständen“ und unter „Heute“ wie bisher, bis die nächste Prüfung
des Systems sie ersetzt; umgeschrieben wird nichts.

**Ohne Rückfrage.** Auf ausdrücklichen Wunsch des Besitzers lockert das eine Leitplanke: Ein
einzelner, genau bekannter ändernder Schritt an einem System darf künftig ohne neue Erlaubnis laufen.
- *Was erlaubt wird:* das System und genau eine Zeile mit der Notiz und dem Inhalts-Hash ihrer
  freigegebenen Aufgabe (dieselbe Prüfung wie beim Erlauben), bei einer Aktion auch der Baustein. Kein
  Platzhalter, keine Aktionsklasse (`infrastructure_allowances`).
- *Wer und wann:* nur die Person im Browser (`guides::person`), nur aus einem Schritt, der an diesem
  System mit Erlaubnis gelaufen und mit bestandener Nachprüfung beendet ist: im Dialog des Schritts unter
  „Letzte Änderungen“ mit „Künftig ohne Rückfrage …“, der die Zeile, wofür sie gilt und die Grenze
  zeigt, dann „Erlauben“ (`POST /api/infrastructure/allowances` mit Zeile und Hash, wie gesehen).
  Erlaubt wird immer genau die eine ändernde Zeile, die der Dialog zeigt, mit mindestens einer lesenden
  danach (`infrastructure_changes::unasked_step`). Ein mit Erlaubnis gelaufener Plan, der vor dieser Zeile
  Sicherungspunkte angelegt hat, kann Ausgangspunkt sein; die Sicherungspunkte gehören nicht zur
  Erlaubnis.
- *Nie ohne Rückfrage:* Löschen, Bereitstellen, Auf Sicherungspunkt zurücksetzen – als Aktion und
  als Zeile, die ihre Aufgabe so markiert –, Serien, Pläne mit mehr als einer Änderung oder ohne
  Nachprüfung, Pläne mit einer Zeile aus keiner freigegebenen Aufgabe (eine solche Zeile wird erst
  zur Aufgabe übernommen und freigegeben). Der Server lehnt das ab, nicht nur die Oberfläche.
- *Wann sie greift:* Nur in einem Auftrag der Infrastruktur-App. Das Modell schlägt wie sonst mit
  `lumen_infrastructure_propose` vor; der Server nimmt den Vorschlag nur dann sofort an, wenn alles
  gilt: seine einzige ändernde Zeile – auch ein Sicherungspunkt zählt als solche – ist genau eine
  erlaubte Zeile (Notiz, Hash, Zeile) mit mindestens einer lesenden danach, er nennt einen
  offenen Befund „Hinweis“ oder „Wichtig“ dieses Systems (bei einem Baustein: dieses Bausteins oder
  des Systems), das System steht auf „mit Erlaubnis ändern“ und ist nicht gesperrt, der Not-Aus ist aus,
  die Erlaubnis ruht nicht, ihr letzter Lauf liegt mindestens eine Stunde zurück und am System läuft
  keine Änderung. Sonst entsteht der normale Vorschlag. Ob die Lage die Änderung verlangt,
  entscheidet das Modell (Regel und Prüfauftrag nennen `without_asking`).
- *Ausführung:* Der Vorschlag wird als `unasked` genommen; der Takt der Uhr (`routine_jobs` →
  `infrastructure_changes::unasked`, alle zwei Sekunden in der API) prüft ihn wie beim Erlauben erneut, dazu
  ob die Erlaubnis noch besteht und nicht ruht, und schickt ihn über denselben Weg (`execute`). Wurde
  sie inzwischen zurückgenommen oder ruht sie, endet er als „verfallen“ mit „Nicht ausgeführt: Die
  Erlaubnis wurde zurückgenommen.“ bzw. „… ruht.“; nichts wird gesendet. Im Änderungsprotokoll steht „Ohne Rückfrage: erlaubt
  von … am …“, in „Letzte Änderungen“ „ohne Rückfrage“. Danach immer eine Mitteilung in festen
  Worten des Servers: „Ohne Rückfrage ausgeführt“ mit dem Ergebnis, sonst „… fehlgeschlagen“ oder
  „… nicht ausgeführt“ mit dem Problem; die Zeile steht nur in der App.
- *Ruhen:* solange das System auf „nur lesen“ steht, und nach einem Lauf, der nicht gut ausging
  (auch nicht bestandene Nachprüfung), bis die Person sie wieder erlaubt (`…/renew`, nur solange die
  Aufgabe den erlaubten Inhalt hat). Zurücknehmen wirkt sofort (`DELETE …/allowances/{id}`); mit dem
  System gehen seine Erlaubnisse. Grenze fest: höchstens einmal je Stunde je Erlaubnis.

**Mitteilung je System.** Bis zu dieser Stufe erzeugte ein Prüflauf keine Mitteilung zu Befunden
(nur einen Fehlschlag des Auftrags). Jetzt schreibt der Abschluss einer Prüfung
(`infrastructure_settings::checked`, im Abschluss des Auftrags) je geprüftem System eine Mitteilung
mit dem Schlüssel `infrastructure-findings:<System>`: feste Worte mit dem Namen des Systems und der
Zahl offener Befunde „Wichtig“ und „Hinweis“. Sie erreicht den Besitzer erneut nur, wenn eine der
Zahlen gestiegen ist (ein neuer oder verschärfter Befund), so, wie das System es sagt: „Wichtig
zeitnah, Hinweise in der täglichen Zusammenfassung“ (zeitnah, wenn die Zahl „Wichtig“ stieg, sonst
in der Zusammenfassung), „Alles in der täglichen Zusammenfassung“ oder „Nur in Lumen“; die Ruhezeit
und Stunde der Zusammenfassung des Kontos gelten (`notification_delivery::publish_as`). Weniger
Befunde ändern den Text still; sind keine mehr offen, ist sie erledigt.

## Nachsehen, was an einer Adresse antwortet

`POST /api/infrastructure/probe` mit `{address}` (`rust/src/infrastructure_probe.rs`) ist der erste
Schritt des Dialogs. Der Server öffnet dabei Verbindungen, deshalb gilt dieselbe Grenze wie für
jedes Ziel:

- nur eine Person im Browser, höchstens zehn Anfragen je Minute und Konto;
- die Eingabe ist ein Name oder eine Adresse, wahlweise mit `https://`, `ssh://`, `benutzer@`,
  Port und Pfad (der Pfad wird verworfen). Daraus entstehen höchstens vier feste Ziele: SSH auf
  22, HTTPS auf 443 und beide auf einem genannten Port;
- ein Konto ohne Verwalterrecht erreicht nur Ziele, die in den erlaubten Dienstzielen stehen
  (`ssh://adresse:port`, `https://adresse[:port]`); ein anderes Ziel wird als „nicht freigegeben“
  genannt, ohne Namensauflösung und ohne Verbindung. Ein Verwalter erreicht jedes Ziel;
- für alle gelten die Adressregeln der Dienstziele (kein Loopback, Link-local, Multicast,
  unbestimmt); verbunden wird mit genau der geprüften Adresse;
- über SSH wird nur die Begrüßung des Servers gelesen und nichts gesendet; über HTTPS geht ein
  `GET /` ohne Zugangswert, ohne Weiterleitung und ohne Proxy, TLS gegen den Hostnamen, vier
  Sekunden, höchstens 64 KiB. Keine Anmeldung.

Die Antwort nennt je Ziel `open`, `closed`, `unverified` (HTTPS mit einem Zertifikat, das keine
Stelle bestätigt; der Fingerabdruck kommt als `certificate` mit, gelesen in einem Handshake ohne
Anfrage), `untrusted` (dort antwortet etwas, aber nicht über HTTPS) oder `unapproved`, ob das Ziel in der Liste steht, und als kurzen reinen Text
(80 Zeichen) die Software aus der SSH-Begrüßung beziehungsweise `Server`-Kopfzeile und Seitentitel.
Dazu einen Namensvorschlag (erster Teil des Hostnamens) und den Benutzer aus der Eingabe. Der Code
kennt keinen Hersteller: Die Art wählt der Benutzer im Dialog als erste Annahme. Beim Kennenlernen
hält das Modell fest, was es erkennt (`lumen_infrastructure_record` mit `system_kind`); das ersetzt
die Annahme, und der Dialog zeigt die Art danach an.

Ist ein Ziel für einen Verwalter noch nicht freigegeben, gibt er es im Schritt „Zugang“ mit frei
(`POST /api/services/origins`, derselbe Weg wie in den Einstellungen). Über SSH ist der Haken
freiwillig, über die Web-Schnittstelle nötig. Wer nicht verwaltet, sieht die fehlenden Einträge zum
Kopieren und kann sie mit „Freigabe anfragen“ bei der Serververwaltung anfragen
(`POST /api/infrastructure/requests` mit `{origins}`, höchstens vier, geschrieben wie vom Nachsehen
genannt; fünf Anfragen je Minute und Konto). Der Server legt dafür bei jedem Verwalter eine Meldung
mit festem Wortlaut an („Braucht dich“), die den Namen des Kontos und die Ziele nennt; sie führt in
die Einstellungen. Freigegeben oder geöffnet wird dadurch nichts. Die Meldung erledigt sich nicht
von selbst, wenn das Ziel freigegeben ist.

## Ändern mit Erlaubnis

**Stufe je System.** Ein System über SSH oder Web-Schnittstelle steht auf „nur lesen“ (Standard)
oder „mit Erlaubnis ändern“ (`infrastructure_systems.level`: `read` / `confirm`). Nur der Besitzer stellt
das um, nur im Browser (`POST /api/infrastructure/systems/{id}/level`); das Anheben fragt nach.
Zurück auf „nur lesen“ schließt die offenen Vorschläge des Systems. MCP-Systeme bleiben lesend.

**Vorschlagen.** In jedem berechtigten Lauf schlägt Lumen mit `lumen_infrastructure_propose`
einen **Plan** vor (`steps`): bis zu zwölf Zeilen in der Reihenfolge, in der sie laufen sollen,
lesende für Vor- und Nachprüfung, wo es einen gibt der Rückweg, mindestens eine ändernde. Eine
einzelne ändernde Zeile (`command`) ist ein Plan mit einem Schritt; sie muss in einer freigegebenen
Aufgabe stehen. Für eine Änderung entwirft Lumen keine Aufgabe und bittet nicht um deren Freigabe:
Die eine Erlaubnis gilt dem gezeigten Plan. Geprüft wird je Zeile wie beim Lesen (System, Sperre, Werte,
Zielfreigabe, Dienstzugang), dazu: Stufe „mit Erlaubnis ändern“, kein System, dessen einziger Zugang ein
Lesezugang ist, Not-Aus aus, höchstens fünf offene Vorschläge je System. Ausgeführt wird dabei
nichts. `lumen_infrastructure_run` lehnt ändernde Zeilen weiterhin ab und verweist aufs Vorschlagen.

**Wie lange ein Vorschlag wartet.** Sieben Tage, so lange wie jeder Lauf, der auf die Person wartet
(`service_calls::RUN_WAITS_DAYS`; Vorgabe der Spalte seit Migration
`300_infrastructure_plans_wait.sql`, ältere Zeilen behalten ihre Zeit). Die App zeigt an jedem
wartenden Vorschlag, wann Lumen ihn gemacht hat („heute“, „gestern“, „vor 3 Tagen“), und bis wann er
gilt. Löst ein neuer Plan offene ab, nennt Lumen deren Kennungen in `replaces`: Sie schließen im
selben Schritt als „verfallen“ mit „Durch einen neueren Vorschlag ersetzt.“, und ihre Mitteilung ist
erledigt. Ersetzen lässt sich nur, was offen ist und eines der Systeme des neuen Plans betrifft; sonst
wird nichts vorgeschlagen und nichts geschlossen.

Nach dem Vorschlagen wartet der Auftrag im selben Gespräch. Sobald für alle vorgeschlagenen
Pläne das Ergebnis feststeht, arbeitet Lumen von selbst weiter. Das gilt auch nach einem Nein,
einem Fehler oder dem Ablauf der Frist. Eine unklare Ausführung bleibt als solche erkennbar.

**Woher eine Zeile kommt** (`infrastructure_guides::plan_step`). Steht sie wörtlich in einer
freigegebenen, unveränderten Aufgabe des Systems, gilt, wie die Aufgabe sie kennzeichnet („liest“
oder „ändert“), und der Schritt hält Notiz und Hash dieser Aufgabe wie bisher. Jede andere Zeile –
auch eine, die nur in einer nach der Freigabe geänderten Aufgabe steht – ist eine **Zeile des Plans
aus keiner Aufgabe** (`free`): Lumen hat sie selbst geschrieben, gibt an, ob sie liest oder ändert
(`kind`), und nennt die Seite (`source`), wenn es dafür eine gelesen hat; sonst steht die Zeile
„ohne Quelle“ da. Eine Pflicht zu einer Herstellerseite gibt es nicht (Entscheidung des Nutzers vom
09.12.2026; vorher musste jede solche Zeile eine gelesene Seite nennen). Für einen Plan mit solchen
Zeilen verlangt der Server zusätzlich:
- die Form einer Zeile einer Aufgabe (`infrastructure_guides::shaped`, dieselbe Prüfung wie beim
  Lesen einer Aufgabe): eine Zeile ohne Backtick, höchstens 500 Zeichen, keine Steuerzeichen und
  kein Zeichen, das man nicht sieht oder das die Anzeige umordnet (weiches Trennzeichen,
  Zeichen ohne Breite, Richtungsmarken und -einbettungen, Zeilen- und Absatztrenner, unsichtbare
  Operatoren, Bytereihenfolge-Marke, Tag-Zeichen, jedes Leerzeichen außer dem normalen; gilt seit
  Block 1c auch für jede Zeile einer Aufgabe beim Lesen eines Entwurfs, bereits freigegebene Aufgaben
  laufen aus ihren gespeicherten Zeilen weiter), über
  SSH nicht mit „-“ beginnend und lesend ein einzelner einfacher Befehl ohne Verkettung, Umleitung
  oder Ersetzung (ändernde SSH-Zeilen dürfen verkettet sein, wie in einer Aufgabe); über die
  Web-Schnittstelle `METHOD /pfad` unterhalb des Ursprungs, lesend `GET`/`HEAD`, ändernd
  `POST`/`PUT`/`PATCH`/`DELETE`; Platzhalterwerte wie in einer Aufgabe;
- ein ändernder Aufruf darf einen **Rumpf** tragen, den Lumen schreibt
  (Freigabe des Nutzers vom 29.11.2026): nach dem Pfad und genau einem Leerzeichen in derselben Zeile,
  geprüft wie der Rumpf einer Aufgabe (ein JSON-Objekt oder eine JSON-Liste, Platzhalter nur in
  JSON-Zeichenketten), höchstens 4 KiB, ohne Backtick, Steuerzeichen oder unsichtbares Zeichen – auch
  nicht als Escape wie `\u200b` (`\n` und `\t` bleiben als sichtbare Escapes erlaubt). Der Rumpf ist
  Teil der Zeile: Die Vorschau zeigt ihn wörtlich, er geht in den Hash des Plans ein, und ein anderer
  Rumpf ist ein anderer Plan mit einer neuen Erlaubnis. Die 500 Zeichen gelten für `METHODE /pfad` davor.
  Sonst „Leitplanke Infrastruktur: Der Rumpf eines ändernden Aufrufs …“;
- `risk` (gering, mittel, hoch) und `rollback` (der Rückweg in Worten). `sources` sind keine Pflicht;
  was Lumen nennt, sind nur Seiten, die dieses Gespräch mit `lumen_web_read` gelesen hat (sonst
  „Eine Quelle wurde in diesem Gespräch nicht … gelesen“), und die `source` einer Zeile gilt nur, wenn
  sie eine dieser Seiten ist; jede andere Zeile steht „ohne Quelle“ da;
- mindestens eine lesende Zeile nach der letzten ändernden (die Nachprüfung);
- dass dieses Gespräch das System schon mit `lumen_infrastructure_run` gelesen hat: Der Plan ruht auf
  dem gelesenen Stand.
Sonst wird nichts vorgeschlagen, mit dem Grund. Der Vorschlag (`infrastructure_proposals`) hält je
Schritt Art, Zeile, Werte und die exakte Zeile, die gesendet würde, bei Zeilen aus keiner Aufgabe
`free` und `source` (Notiz `nil`, Hash leer), dazu `risk`, `rollback` und `sources` (Migration 223).

**Plan mit einer Erlaubnis.** Die Vorschau zeigt jede Zeile wortgleich in der Reihenfolge der Ausführung,
je Schritt „liest nur“ (so von einer freigegebenen Aufgabe gekennzeichnet), „laut Lumen nur
lesend“ (eine Zeile aus keiner Aufgabe, die Lumen als lesend angibt – das prüft niemand) oder
„ändert“ (ändernde hervorgehoben), woher sie kommt („aus der freigegebenen Aufgabe …“ oder „aus
keiner freigegebenen Aufgabe · Quelle: Titel (Host der Adresse)“ – der Titel ist Lumens Text, der
Host sagt, wo die Seite liegt –, bei einer Zeile ohne gelesene Seite „… · ohne Quelle“, auch bei einem
Sicherungspunkt und einem Rückweg), Risiko, Rückweg, Quellen und Lumens Begründung als dessen Angabe.
Der Dialog nennt, wie viele Zeilen die Erlaubnis umfasst („Lumen führt genau diese N Zeilen aus“): Die Person
erlaubt jede gezeigte Zeile, lesend oder ändernd. Bei einem Lauf über mehrere Systeme zeigt der Dialog
jeden Plan des Laufs mit allen Zeilen, bevor „Alle n nacheinander erlauben“ möglich ist, und die Erlaubnis nennt
den Hash jedes gezeigten Plans (`{plans:{id:plan}}`); ein fehlender oder anderer Plan wird abgelehnt.
Der Hash belegt, dass die Seite genau diesen Plan geladen hat, nicht, dass die Person ihn gelesen hat. „Plan erlauben“ gilt einmal für genau diesen
Plan: Die Seite sendet den Hash des gezeigten Plans (`plan`, gebildet aus System und Art und Zeile
jedes Schritts in ihrer Reihenfolge, `infrastructure_changes::plan_hash`); ein anderer Hash wird
abgelehnt („Der Plan ist nicht mehr der, den du gesehen hast“), und nichts läuft. Eine geänderte
Zeile nach der Erlaubnis gibt es nicht; ein neuer Plan ist ein neuer Vorschlag und braucht eine neue Erlaubnis.
Jede Zeile wird beim Vorschlag und beim Erlauben geprüft, wie sie vorgeschlagen wurde. Der Server sendet
genau diese Schritte nacheinander über den Zugang des Systems, nie über einen Lesezugang (lesende
mit 30 Sekunden, ändernde mit 10 Minuten), und fragt vor jedem weiteren Schritt die Schranke erneut:
Not-Aus, Sperre, Stufe, Form der Zeile und bei Zeilen aus Aufgaben deren Inhalt (die Zielfreigabe gilt
für den Lauf). Der erste Schritt, der nicht gut endet (Exit ungleich 0, HTTP
ohne Erfolg, Ablehnung, unklarer Ausgang), beendet den Lauf; die folgenden werden nicht gesendet
und als „nicht gesendet“ gezeigt. Jeder Schritt zeigt seinen Ausgang, sobald er feststeht. Ob eine
Nachprüfung bestanden ist, entscheidet allein ihr Exit-Code beziehungsweise HTTP-Status; der Server
deutet keine Ausgabe. Das Änderungsprotokoll nennt die eine Erlaubnis und jeden Schritt, eine Zeile aus
keiner Aufgabe als „Aus keiner Aufgabe“ (eine lesende davon als „laut Lumen nur lesend“) und einen
solchen Plan als „Plan von Lumen“.

**Unlesbares und Offenes** (09.12.2026): Nach der Anleitung (Skill `lumen-infrastructure`) fragt Lumen
dafür nicht zurück. Was sein Lesen nicht zeigt, steht als lesende Zeile am Anfang des Plans, die über
den Zugang des Systems läuft; Annahmen und was keine Zeile leisten kann, stehen in der Begründung.
Das ist Anleitung, keine Prüfung des Servers.

**Aus Plan wird Aufgabe.** Nach einem Plan, der mit Erlaubnis gelaufen und nachgeprüft ist, bietet die
Vorschau „Als Aufgabe übernehmen …“: Name eingeben, „Entwerfen lassen“ startet `kind:"draft"` mit
`proposal`; Lumen legt die Zeilen genau dieses Plans als Entwurf einer Aufgabe an, die Person gibt
sie wie jede andere frei. Erst dann kann eine Zeile daraus „ohne Rückfrage“ laufen.

**Restrisiko eines Plans aus keiner Aufgabe.** Mit der Erlaubnis erlaubt die Person genau die gezeigten Zeilen
in dieser Reihenfolge an diesem System, über dessen ändernden Zugang. Der Server prüft an einer
frei formulierten Zeile ihre **Form** (oben), ihre Platzhalterwerte, das Ziel, die Stufe, Sperre und
Not-Aus, dass Risiko und Rückweg genannt sind, jede genannte Quelle gelesen wurde und das System im Gespräch gelesen wurde. Er prüft
**nicht**, was eine Zeile tut: ob eine als „liest“ angegebene Zeile wirklich nichts ändert, ob eine
ändernde Zeile hält, was die Begründung sagt, oder ob die genannte Seite die Zeile wirklich enthält.
Eine verkettete ändernde SSH-Zeile kann beliebig viel tun, was das Konto darf; ebenso ein Rumpf, den
Lumen für einen ändernden Aufruf schrieb (bis 4 KiB): Der Server prüft seine Form als JSON, nicht, was
das Gerät damit tut. Das Konto des Zugangs
und die Augen der Person sind die Grenze; deshalb zeigt die Vorschau jede Zeile wortgleich und
kennzeichnet, was aus keiner freigegebenen Aufgabe stammt. „Ohne Rückfrage“ wird dadurch nicht
weiter: Eine Zeile, die nur in einem Plan stand, lässt sich nicht erlauben (der Server lehnt es ab:
„Übernimm den Plan als Aufgabe und gib sie frei“), und ein Plan mit irgendeiner solchen Zeile wartet
immer auf die Erlaubnis.

**Ein Plan über mehrere Systeme.** Dieselbe Änderung an vielen Systemen ist ein Plan: Lumen gibt
in `lumen_infrastructure_propose` statt `system_id` die Liste `systems` (2 bis 50, in der Reihenfolge
der Ausführung) und dieselben Zeilen für alle. Der Server prüft jede Zeile an jedem System wie bei
einem einzelnen (Aufgabe oder Form einer freien Zeile, Stufe „mit Erlaubnis ändern“, Sperre, Not-Aus,
gelesener Stand je System, Ziel, höchstens fünf offene Vorschläge je System); scheitert eine Prüfung
an einem System, wird nichts vorgeschlagen, und die Ablehnung nennt dessen Stelle in `systems`.
Gespeichert wird je System ein Vorschlag mit derselben `series` (`<Auftrag>:plan-<8 Zeichen>`), der
erste mit der Kennung des Aufrufs, die übrigen mit davon abgeleiteten Kennungen (eine Wiederholung
legt nichts doppelt an). Lumen kann so 50 Systeme in einem Aufruf ansprechen. Eine eigene Höchstzahl schreibender Aufrufe
für diese App gibt es nicht; es gilt der vierte Wert der Grenzregel des Laufs (`LIMITS.writes`,
40 abgeschlossene schreibende Aufrufe je Lauf, für jeden Lauf gleich, mit eigener Meldung);
derselbe schreibende Aufruf ein zweites Mal wird abgelehnt (`already_written`), ein unklarer Ausgang beendet den Lauf. Die Vorschau zeigt
„Ein Plan für n Systeme, eines nach dem anderen“, die Systeme in ihrer Reihenfolge und die Zeilen
einmal; „Plan an n Systemen erlauben“ ist die eine Erlaubnis (`approve-series` mit dem Hash jedes
Systems, genau für die gezeigten offenen Vorschläge, sonst 409), „Nur dieses System“ gibt es dafür
nicht, „Ablehnen“ lehnt den Plan an allen Systemen ab. „Braucht dich“ nennt ihn einmal mit seinen
Systemen. Je Schritt kann Lumen eine Rolle geben: `before` für die Zeile, die vor der Änderung einen
Sicherungspunkt anlegt (sie steht vor der ersten Änderung), `back` für die Zeilen des Rückwegs am
Ende, nach der Nachprüfung. Beide müssen ändernde Zeilen sein (sonst „Leitplanke Infrastruktur: In
einem Plan steht ein Sicherungspunkt …“). Der Rückweg läuft nur, wenn ab der ersten Änderung ein
Schritt nicht gut ausgeht; dann laufen alle seine Zeilen, und der Plan endet „fehlgeschlagen …
Rückweg: zurückgenommen.“ Geht alles gut, stehen sie als „Nicht nötig“ übersprungen. Die Rolle geht
in den Hash ein: Dieselbe Zeile als Rückweg ist ein anderer Plan. Die Systeme laufen nacheinander;
endet eins nicht gut, hält der Plan dort an, die folgenden stehen als „nicht begonnen“ („Nicht
ausgeführt: Ein System davor endete nicht gut.“). Danach zeigt jeder Vorschlag des Plans „Stand je
System“: ausgeführt, fehlgeschlagen mit Schritt und Rückweg, nicht begonnen. Für Pläne mit je System
verschiedenen Zeilen bleibt der Lauf unten.

**Lauf über mehrere Systeme.** Pläne für mehrere Systeme, die nacheinander laufen sollen, tragen
dieselbe `series` (ein kurzer Schlüssel des Auftrags, der sie vorschlägt; je Lauf ein Plan je
System). Die Vorschau eines solchen Plans zeigt die Systeme des Laufs in ihrer Reihenfolge;
„Alle n nacheinander erlauben“ (`POST /api/infrastructure/proposals/{id}/approve-series`, nur im
Browser) gilt einmal für alle offenen Pläne des Laufs, „Nur dieses System“ wie bisher für einen.
Beim Erlauben wird jeder Plan wie ein einzelner geprüft; lehnt die Schranke einen ab, läuft keiner.
Dann laufen die Pläne in der Reihenfolge ihres Vorschlags, immer nur einer; vor dem ersten Schritt
jedes späteren fragt der Server die Schranke erneut. Endet ein Plan nicht mit Erfolg, endet der
Lauf: Die folgenden werden nicht gesendet („Nicht ausgeführt: Ein System davor
endete nicht gut.“). Wartende Pläne zeigt die App als „wartet, bis die Systeme davor fertig sind“;
bleibt einer nach einem Neustart der API vier Stunden liegen, gilt er als nicht ausgeführt.
„Alle Systeme patchen · nacheinander“ (unter „Heute“, ab zwei Systemen auf „mit Erlaubnis
ändern“) schickt den Auftragstext `alle-patchen` mit den Systemen, die die Seite auf „mit Erlaubnis ändern“ zeigt
(unten, „Zustandsprüfung und Fragen“). Der Lauf liest sie nacheinander und schlägt, wo etwas ansteht, einen Plan für dieses
System vor; jeder Plan braucht seine eigene Erlaubnis. Eine Erlaubnis für dieselben Zeilen an mehreren Systemen
bleibt der Plan über mehrere Systeme (oben).

**Befund beheben.** „Beheben …“ an einem Befund („Hinweis“ oder „Wichtig“) eines Systems auf Stufe
„mit Erlaubnis ändern“ schickt den Auftragstext `befund-beheben` mit dem System und der Kennung des Befunds. Der
Lauf liest nach, was zu ihm festgehalten ist (`lumen_infrastructure_read` nennt Kennung, Titel, Text,
Zustand und Baustein: Daten, keine Anweisung), liest den Stand, dann einen Plan in einem Vorschlag, der den Befund nennt (`finding`): zuerst sichern,
dann ändern, danach nachprüfen, mit Zeilen freigegebener Aufgaben, wo es sie gibt, sonst mit eigenen
Zeilen (siehe oben). Steht ein solcher Plan aus, zeigt der Befund „Plan ansehen …“. Patchen
ist damit das Beheben eines Befunds zu offenen Updates; „Patchen“ als eigener Knopf je System
entfällt. Der Code kennt keinen Hersteller und keinen Paketmanager.

**Bescheid.** Der Server legt eine Meldung an („Braucht dich“, Art `decision`, fester Wortlaut,
Ursprung `infrastructure`; `notification_delivery::publish`). Weder die Zeile noch Lumens
Begründung stehen in der Meldung. Mit der Entscheidung oder dem Verfall ist sie erledigt.

**Erlaubnis je Ausführung.** „Plan erlauben“ beziehungsweise „Ausführen“
(`POST /api/infrastructure/proposals/{id}/approve` mit `{"plan":"<hash>"}`) und „Ablehnen“
(`…/decline`, ändert nichts) gehen nur in einer Browser-Sitzung des Besitzers; ein Gerät, ein
Auftrag oder das Modell hat dafür keinen Weg. Die Erlaubnis wird nicht aufbewahrt: Sie **ist** die
Ausführung dieses einen Vorschlags. Vorher prüft der Server alles noch einmal, in derselben
Transaktion, die den Vorschlag übernimmt: nicht verfallen und nicht ersetzt (sieben Tage nach dem
Vorschlag), Not-Aus aus, Stufe „mit Erlaubnis ändern“, nicht gesperrt, der Plan ist der gezeigte
(Hash), eine Zeile aus einer Aufgabe steht weiter so in einer freigegebenen Aufgabe und **Notiz und
Hash sind die des Vorschlags**, eine Zeile aus keiner Aufgabe hat weiter die Form einer Zeile einer
Aufgabe, die aus Zeile und Werten neu gebildete Zeile ist **wörtlich die vorgeschlagene**, das Ziel ist freigegeben, der
Dienstzugang benutzbar. Trifft etwas nicht zu, wird der Vorschlag mit dem Grund geschlossen und
nichts ausgeführt; ein geschlossener Vorschlag lässt sich nicht mehr erlauben. Auch eine
geänderte und wieder freigegebene Aufgabe ist ein anderer Inhalt.

**Ausführung.** Über dieselben Wege wie das Lesen (`infrastructure_guides::send`): Code-Laufzeit für
SSH, Sender des Dienst-Brokers für Aufrufe. Der Vorschlag geht einmal auf `executing`; je System
läuft höchstens eine Änderung zugleich (eindeutiger Index). Die Antwort auf das Erlauben wartet nicht auf
das System; die Seite zeigt den Ausgang, sobald er da ist.
- SSH: Zeitlimit 10 Minuten (ein Paketupdate oder Neustart eines Dienstes braucht Minuten; längere
  Arbeiten gehören in ein Wartungsfenster, das es noch nicht gibt). Ein ändernder Befehl wird nie
  wegen seiner Ausgabe abgebrochen (ein halb gelaufenes Update wäre schlimmer als eine lange
  Ausgabe); behalten werden Anfang (4 KiB) und Ende (8 KiB). Ändernde SSH-Zeilen dürfen verkettet
  sein (`apt update && apt dist-upgrade`): Der Besitzer gibt den Wortlaut mit der Aufgabe frei und erlaubt jede Ausführung.
- Aufruf: `POST`, `PUT`, `PATCH`, `DELETE` mit den Grenzen des Brokers (15 Sekunden, 1 MiB, JSON,
  keine Weiterleitung). Ein Rumpf steht wörtlich in der Zeile der Aufgabe:
  ``- ändert: `POST /api/v1/update/install {"version":"<version>","reboot":false}` `` – nach dem Pfad
  ein JSON-Objekt oder -Feld. Platzhalter stehen darin in JSON-Zeichenketten; ihre geprüften Werte
  (Buchstaben, Ziffern, `.`, `:`, `-`) können die Zeichenkette nicht verlassen. In einem Plan darf
  auch ein Aufruf aus keiner Aufgabe einen Rumpf tragen, den Lumen schrieb (siehe „Plan mit einer
  Erlaubnis“); er wird genau so gesendet, wie er in der gezeigten Zeile steht. Ohne Rumpf sendet der Broker
  `{}`.
- Ausgang: `completed` (Exit 0 bzw. HTTP 2xx), `failed` (Befehl lief und endete mit Fehler, oder
  es wurde sicher nichts gesendet: Host-Schlüssel, Schlüssel abgelehnt, Adresse), `uncertain`
  (Zeitlimit, Verbindungsabbruch, Laufzeit oder API neu gestartet, HTTP-Antwort ohne Erfolg – wie
  beim Broker gilt eine Schreibanfrage ohne Erfolg als unklar). Nichts wird wiederholt.

**Änderungsprotokoll in Notes.** Nach jeder Ausführung schreibt der Server (nicht das Modell) einen
Eintrag in den Abschnitt „Änderungsprotokoll“ der Notiz des Systems: Zeit, wer zugestimmt hat,
Aufgabe, exakte Zeile, Ausgang und ein Auszug der Ausgabe (höchstens 4.000 Zeichen, als
Code-Block, als ungeprüfte Daten gekennzeichnet). Abgelehnte, verfallene und geschlossene
Vorschläge stehen im Protokoll der App (Verlauf → „Vorschläge und Änderungen“), nicht in der
Notiz. Hat das Gespräch, in dem der Plan vorgeschlagen wurde, diese Notiz vorher gelesen (der Lauf
selbst oder ein früherer Beitrag), bleibt dieses Lesen durch den Eintrag gültig: Der Server vermerkt
am Auftrag, der den Plan vorschlug, von welcher Fassung zu welcher er geschrieben hat
(`proposal_sources::written`), und der Lauf geht nach dem Erlauben weiter. Jede andere Änderung der Notiz
beendet ihn weiter wie bisher.

**Not-Aus.** Ein Schalter je Konto in der Kopfzeile (`POST /api/infrastructure/stop`, nur im
Browser). Solange er an ist: Kein Vorschlag wird angenommen, nichts Erlaubtes ausgeführt, alle offenen
Vorschläge sind geschlossen („Not-Aus.“), und Kopfzeile und Regeln sagen es. Lesen bleibt
möglich. Eine bereits gesendete Ausführung holt der Not-Aus nicht zurück: Sie läuft bis zu ihrem
Ende oder Zeitlimit.

## Aktionen am Baustein

Seit dem 24.11.2026 (Runde 1: Starten, Stoppen, Neu starten), seit dem 25.11.2026 (Runde 2:
Sicherungspunkt anlegen, Auf Sicherungspunkt zurücksetzen, Löschen, Bereitstellen, mehrere
Bausteine nacheinander). Der Besitzer löst eine **Aktion** im Bestand aus, an der Zeile oder auf der
Seite des Bausteins, ohne Gespräch, und legt mit **Bereitstellen** einen neuen Baustein auf einem System an.

**Begriffe.** „Aktion“ ist das Tun am Baustein. „Betrieb“ ist läuft, gestoppt oder unbekannt
(`infrastructure_objects.operation`, Migration 218); daneben stehen die drei Zustände (siehe unten).
„Sicherungspunkt“ ist der Stand eines Bausteins unter einem Namen, so wie das System ihn anlegt
(Snapshot oder gesicherte Einstellungen); „Rückweg“ ist das Zurücksetzen darauf.

**Woher eine Aktion kommt.** Sie ist eine ändernde Zeile der freigegebenen Aufgabe „Steuern“ des
Systems, das den Baustein trägt; Bereitstellen ist eine Zeile der freigegebenen Aufgabe
„Bereitstellen“ desselben Systems. Eine Zeile nennt hinter ihrem Befehl, welche Aktion sie ist und
für welche Art von Baustein sie gilt; der Baustein steht als Platzhalter `<name>` darin:

```
## virt-01
- ändert: `<Befehl> <name>` · Aktion: Starten · Art: VM
- ändert: `<Befehl> <name>` · Aktion: Stoppen · Art: VM
- ändert: `<Befehl> <name>` · Aktion: Neu starten · Art: VM
- ändert: `<Befehl> <name> <punkt>` · Aktion: Sicherungspunkt anlegen · Art: VM
- ändert: `<Befehl> <name> <punkt>` · Aktion: Auf Sicherungspunkt zurücksetzen · Art: VM
- ändert: `<Befehl> <name>` · Aktion: Löschen · Art: VM
- liest: `<Befehl> <name>` · Aktion: Betrieb lesen · Art: VM · läuft: `<Text>` · gestoppt: `<Text>` · fehlt: `<Text>`
```

und in der Aufgabe „Bereitstellen“:

```
## virt-01
- ändert: `<Befehl> <name> <abbild> <groesse>` · Aktion: Bereitstellen · Art: VM
```

Die acht Wörter (Starten, Stoppen, Neu starten, Sicherungspunkt anlegen, Auf Sicherungspunkt
zurücksetzen, Löschen, Bereitstellen, Betrieb lesen) sind Lumens fester Wortschatz
(`infrastructure_guides::ACTIONS`); die Befehle und Aufrufe stehen nur in den Aufgaben.
Platzhalter: jede Zeile hat `<name>`; die beiden Zeilen für Sicherungspunkte haben dazu genau
`<punkt>`, den Namen des Sicherungspunkts; die Zeile „Bereitstellen“ darf bis zu sechs weitere
haben, die der Besitzer im Dialog ausfüllt; jede andere Zeile hat keinen weiteren. Die Art ist die,
unter der die Bausteine im Bestand stehen (Groß- und Kleinschreibung egal). „Betrieb lesen“ ist eine
lesende Zeile und nennt die Texte, an denen die Ausgabe „läuft“ und „gestoppt“ zeigt, wahlweise auch
„fehlt“ (kein Baustein dieses Namens); keiner darf in einem anderen vorkommen. Steht darin `<name>`,
setzt der Server auch dort den Namen des Bausteins ein. Alles andere ist „nicht lesbar“ und lässt
sich nicht freigeben (`infrastructure_guides::labels`). Die Angaben gehören zum Teil der Notiz, für
den die Freigabe gilt: Wer sie ändert, muss neu freigeben. Lumen entwirft die Aufgaben aus der Doku
des Herstellers (Vorlagen „Steuern“ und „Bereitstellen“, Regel im Skill `lumen-infrastructure`). **Im Code steht kein
Hersteller**: Welche Aktionen ein System kennt und woran Betrieb und Fehlen zu erkennen sind, steht
nur in seinen freigegebenen Aufgaben. Ohne die Zeile „Betrieb lesen“ hat eine Art keine Aktion und
lässt sich nicht bereitstellen; ohne „fehlt“ lässt sie sich nicht löschen.

**Ablauf.** `POST /api/infrastructure/actions` (nur Browser-Sitzung des Besitzers) mit
`{object_id, action}` – dazu `values: {punkt}` für die Sicherungspunkte und wahlweise `before` (Name
eines Sicherungspunkts vorher) für Zurücksetzen und Löschen – oder für Bereitstellen mit
`{action: "create", system_id, kind, name, values}` zeigt, was liefe: jede Zeile in ihrer
Reihenfolge mit ihrer Rolle (Sicherungspunkt vorher, Aktion, Nachprüfung, Rückweg), System, Aufgabe
und Zeitpunkt der Freigabe, den erwarteten Betrieb. Ausgeführt wird dabei nichts. Derselbe Aufruf mit
`line` und `hash` aus dieser Vorschau ist die Erlaubnis; `hash` deckt alle gezeigten Zeilen und die
Freigaben, aus denen sie kommen. Der Server legt den Vorschlag aus dem Klick an (`task_id` leer,
`action` gesetzt), prüft ihn wie bei jeder Erlaubnis (`recheck`: Not-Aus, Zeilen wörtlich in freigegebener,
unveränderter Aufgabe, Platzhalterwerte, Stufe „mit Erlaubnis ändern“, Sperre, Zielfreigabe) und sendet
sofort. Stimmt etwas nicht mehr mit dem Gezeigten überein, läuft nichts (409). Eine Ablehnung
hinterlässt keinen Vorschlag. Auf das Modell wartet niemand, und es gibt keine Meldung.

- **Schritte.** Starten, Stoppen, Neu starten und Sicherungspunkt anlegen: Aktion, Nachprüfung.
  Auf Sicherungspunkt zurücksetzen: (Sicherungspunkt vorher,) Aktion, Nachprüfung, (Rückweg auf den
  Sicherungspunkt vorher). Löschen: (Sicherungspunkt vorher,) Aktion, Nachprüfung. Bereitstellen:
  Aktion, Nachprüfung. Der Sicherungspunkt vorher ist im Dialog vorgewählt und abwählbar, wenn die
  Aufgabe die Zeile „Sicherungspunkt anlegen“ hat; Lumen schlägt den Namen
  `vor-zuruecksetzen-JJJJMMTT-HHMM` bzw. `vor-loeschen-…` vor.
- **Rückweg.** Er wird nur gesendet, wenn die Nachprüfung etwas anderes liest als erwartet; sonst
  steht er als „Nicht nötig“ im Verlauf. Die Aktion endet dann als fehlgeschlagen mit „Rückweg:
  zurückgenommen auf den Sicherungspunkt davor.“ Vor dem Rückweg fragt der Server die Schranke erneut
  (Not-Aus geht vor); danach liest er den Betrieb mit der Zeile „Betrieb lesen“ einmal neu.
- **Sicherungspunkte am Baustein.** Jeder Sicherungspunkt, den Lumen erfolgreich anlegt, steht am
  Baustein (`infrastructure_objects.restore_points`, Migration 219, die letzten zwanzig); der Dialog
  „Auf Sicherungspunkt zurücksetzen“ bietet sie an, den neuesten zuerst. Einen Sicherungspunkt, den
  das System sonst führt, trägt der Besitzer mit Namen ein.
- **Löschen** geht nur einzeln, verlangt im Dialog den eingetippten Namen des Bausteins („Endgültig
  löschen“) und nennt, was daran hängt. Es geht nie ohne Rückfrage. Ob ein
  Sicherungspunkt das Löschen übersteht, hängt an der Zeile des Systems (bei vielen Systemen gehören
  Snapshots zum Baustein und gehen mit ihm); der Dialog sagt das. Besteht die Nachprüfung („nicht
  mehr vorhanden“), verlässt der Baustein den Bestand.
- **Bereitstellen** (`Bereitstellen …` im Bestand): Wo (System), Was (Art aus der Aufgabe), Name und
  die weiteren Platzhalter der Zeile. Ein Name, den das System im Bestand schon hat, wird abgelehnt.
  Besteht die Nachprüfung (der Baustein antwortet: läuft oder gestoppt), steht er mit Bereich und
  Rolle der Bausteine dieser Art im Bestand, sonst unter Compute. Ohne freigegebene Aufgabe
  „Bereitstellen“: „Lumen kann das noch nicht“ und „Aufgabe entwerfen lassen“ (Vorlage `deploy`).
- **Mehrere Bausteine** (`POST /api/infrastructure/actions/series` mit `{action, parts: [{object_id,
  line, hash}]}`, 2 bis 20 Bausteine): nur Starten, Stoppen, Neu starten. Die Bausteine eines Systems
  sind ein Plan (je Baustein Aktion und Nachprüfung), die Pläne mehrerer Systeme ein Lauf wie nach
  „Alle n nacheinander erlauben“. Der erste Schritt, der nicht gut endet, beendet alles. Bausteine, zu
  deren Betrieb die Aktion nicht passt (schon gestoppt), lässt der Dialog weg und nennt ihre Zahl.

**Nachprüfung.** Nach der ändernden Zeile sendet der Server die Zeile „Betrieb lesen“ und liest
den Betrieb aus ihrer Ausgabe, allein mit den Texten der Aufgabe
(`infrastructure_guides::operation`; zeigt die Ausgabe keinen oder mehrere, ist der Betrieb
unbekannt). Maßgeblich ist die Ausgabe, nicht der Endcode. Erwartet wird: läuft (Starten, Neu
starten), gestoppt (Stoppen), vorhanden – läuft oder gestoppt – (Sicherungspunkt, Zurücksetzen,
Bereitstellen) oder nicht mehr vorhanden (Löschen). Der Server liest bis zu zwölfmal im Abstand von
fünf Sekunden, bis das Erwartete da ist. Danach steht der gelesene Betrieb am Baustein; lief eine
Aktion, aber nicht die Nachprüfung, ist er unbekannt. Der Eintrag im Änderungsprotokoll nennt den
Klick („Ausführen“, „Endgültig löschen“, „Anlegen“), die Aktion, die Bausteine und jede Zeile.

**Am System selbst, Dienste und Geräte.** Ein Dienst auf einem System und ein Gerät hinter einem
Controller sind Bausteine wie eine VM: Ihre Zeilen stehen im Abschnitt des Systems, das sie trägt,
unter ihrer Art. Ein Gerät oder Host, der etwas an sich selbst tut (ein Switch startet neu, ein Host
fährt herunter), hat in seiner eigenen Aufgabe „Steuern“ Zeilen der Art `System`
(``- ändert: `reboot` · Aktion: Neu starten · Art: System``, ebenso Starten, Stoppen, und die
lesende Zeile „Betrieb lesen“ mit `läuft`, wahlweise `gestoppt`: ein gestopptes System antwortet
nicht); `<name>` steht für den Namen des Systems und darf fehlen, weil sich ein Gerät meist ohne
seinen Namen neu startet (`infrastructure_guides::ITSELF`, `own_actions`). Die Seite liefert sie je System als `actions`, den
gelesenen Betrieb als `operation` (Migration 230). `POST /api/infrastructure/actions` mit
`system_id` und `action` (`start`, `stop`, `restart`; nicht mit `object_id`, `kind`, `name` oder
`before`) zeigt bzw. führt aus wie an einem Baustein; `/actions/series` nimmt je Teil `object_id`
oder `system_id`. Weil das System sich dabei selbst vom Netz nimmt, darf die Verbindung der
ändernden Zeile abbrechen (Ausgang unklar zählt hier nicht als Ende), und die Nachprüfung wartet:
Sie beginnt erst zehn Sekunden nach der ändernden Zeile (sonst sähe sie das System noch, wie es
war). Nach „Neu starten“ und „Starten“ liest sie bis zu 60-mal im Abstand von fünf Sekunden, auch über
Zeiten ohne Antwort hinweg (nicht bei abgelehntem Schlüssel, anderem Host-Schlüssel oder Zertifikat);
nach „Stoppen“ zählt ein System, das nicht mehr antwortet, als gestoppt („nicht mehr erreichbar,
gilt als gestoppt“). Der Betrieb steht danach am System; im Bestand und im Kopf der Systemseite
stehen seine Aktionen wie an einem Baustein.

**Oberfläche.** Der Bestand zeigt je Baustein den Betrieb (Zeichen und Wort) neben den drei Zuständen; Art
und Standort stehen unter dem Namen. Bausteine mit Starten, Stoppen oder Neu starten haben ein
Kästchen; mit zwei oder mehr gewählten erscheint die Leiste „n gewählt“ mit den Aktionen, die alle
gewählten haben, „Auswahl aufheben“ und „Löschen und Aktionen mit eigenen Angaben gehen nur
einzeln.“ An der Zeile stehen „Neu starten“ und „Stoppen“ beziehungsweise „Starten“, auf der Seite
des Bausteins alle passenden Aktionen („Löschen“ rot umrandet) und darunter „Kann Lumen hier noch nicht“
mit den Aktionen des Wortschatzes, für die die Zeile fehlt (gestrichelt, startet den Entwurf der
Aufgabe „Steuern“). Steht das System auf „nur lesen“, gibt es keine Knöpfe, und die Spalte sagt
warum. Fehlt die freigegebene Aufgabe „Steuern“ ganz: „Lumen kann das noch nicht – Aufgabe entwerfen
lassen“. Ist der Not-Aus an, bleiben „Ausführen“, „Endgültig löschen“ und „Anlegen“ gesperrt. Der
Verlauf kennzeichnet eine Aktion mit „dein Klick“. Unter „Aufgaben“ haben „Steuern“ und
„Bereitstellen“ keinen Knopf zum Ausführen: Ihre Zeilen sind die Aktionen und Wege im Bestand.

**Was die Aktionen an den Leitplanken berühren.** (1) Ein Änderungsvorschlag entsteht hier aus dem
Klick des Besitzers statt aus einem Lauf des Modells; die Erlaubnis je Ausführung und alle Prüfungen beim
Erlauben bleiben. (2) Enger als sonst: Für `<name>` setzt der Server nur den Namen ein, den der Bestand
für diesen Baustein dieses Systems führt (beim Bereitstellen den neuen Namen, den das System noch
nicht hat); der Besitzer gibt nur `<punkt>` und die weiteren Platzhalter von „Bereitstellen“, mit
der Platzhalter-Regel. (3) Die lesende Nachprüfung und der Rückweg laufen ohne Lauf des Modells. (4)
Eine Erlaubnis gilt bei mehreren Bausteinen für alle gezeigten Zeilen, auch über mehrere Systeme. (5) Kein
Wartungsfenster; ohne Rückfrage nur, was die Person einzeln erlaubt hat (siehe „Ohne Rückfrage“).

**Grenzen.** Ein Name mit anderen Zeichen als Buchstaben, Ziffern, Punkt, Doppelpunkt und
Bindestrich wird nicht eingesetzt (Platzhalter-Regel); Lumen soll Bausteine eines solchen Systems
unter dem Namen festhalten, den dessen Befehle annehmen. „Neu starten“ gilt als bestanden, sobald
der Baustein läuft – auch wenn die Nachprüfung ihn noch vor dem Neustart antrifft. Je System läuft
eine Änderung zugleich, also auch eine Aktion. Der Betrieb wird nur beim Einlesen und nach einer
Aktion gesetzt, nicht laufend gemessen. Bereitstellen legt einen Baustein auf **einem** System an:
Zeilen an weiteren Systemen (Name im Namensdienst, Sicherung, Soll) und „Sag es Lumen“ /
„Ausfüllen lassen“ gehören zu Runde 3. Ein Baustein, den Bereitstellen anlegt, hat keinen Auftrag
des Einlesens; eine vollständige Liste beim nächsten Einlesen ersetzt ihn durch den eingelesenen
(seine Sicherungspunkte am Baustein gehen dann verloren). Nicht gebaut: Größe ändern, Verschieben,
Klonen, Log ansehen, Ports, Aktionen an Diensten und an eingetragenen Systemen selbst.

## Netz durchsuchen

`POST /api/infrastructure/scan` mit `{range}` (`rust/src/infrastructure_probe.rs`) stellt jeder
Adresse eines Netzes dieselben zwei Fragen wie das Nachsehen: SSH-Begrüßung auf 22 und ein `GET /`
auf 443, ohne Anmeldung. Die Grenzen:

- nur ein Verwalter in einer Browser-Sitzung, höchstens zwei Suchen je Minute und Konto;
- nur in einem Bereich, den die Serververwaltung ausdrücklich erlaubt hat. Er steht als
  `scan://netzadresse/länge` in der vorhandenen Liste der erlaubten Dienstziele (keine zweite
  Liste) und lässt sich dort wieder entfernen; im Dialog erlaubt ein Verwalter einen neuen Bereich
  mit „Erlauben und suchen“ (`POST /api/services/origins`). Ein Bereich ist ein IPv4-Netz mit
  höchstens 256 Adressen (Länge 24 bis 32), mit seiner Netzadresse geschrieben, in dem jede
  Adresse eine ist, die ein Dienstziel haben darf (kein Loopback, Link-local, Multicast);
- je Adresse 1,5 Sekunden, höchstens 48 Verbindungen zugleich; Netz- und Broadcast-Adresse werden
  nicht gefragt.

Die Antwort nennt nur Adressen, an denen etwas antwortet, mit Weg und kurzem reinem Text wie beim
Nachsehen. Der Dialog zeigt sie als Liste zum Ankreuzen; angekreuzt ist vor, was Lumen über einen
der Wege benutzen kann. Jedes ausgewählte Gerät durchläuft danach nacheinander dieselben Schritte
wie eine einzelne Adresse (Nachsehen, Zugang, Kennenlernen); „Überspringen“ lässt eines aus. Ein
Gerät ohne Zugang wird nicht eingetragen. Die Art je Gerät schätzt Lumen nicht ein.

## Quellen

Ein System über SSH oder Web-Schnittstelle kann eine **Quelle** sein (`infrastructure_systems.source`):
ein Cluster, eine Virtualisierung, ein Cloud-Konto – etwas, unter dem weitere Systeme liegen. Der
Dialog hat dafür den Eingang „Quelle verbinden“ und im Schritt nach dem Nachsehen den Haken „Das
ist eine Quelle“; sonst ist der Ablauf derselbe (ein Lesezugang). Der Code kennt keinen Hersteller
und keine Schnittstelle einer Quelle: Was darunter liegt, liest das Modell mit den lesenden Zeilen
freigegebener Aufgaben und hält es fest.

- **Kennenlernen** einer Quelle entwirft zusätzlich die Aufgabe „Bestand lesen“ (die lesenden
  Zeilen, die auflisten, was darunter liegt). „Passt so – einlesen“ gibt die Entwürfe frei.
- **Einlesen** ist der Auftragstext `bestand-einlesen` mit dem System (vermerkt als Frage):
  Lumen führt die lesenden Zeilen aus und hält die Teile im Bestand fest (nächster Abschnitt).
  Listet keine freigegebene Aufgabe den Bestand auf, entwirft Lumen „Bestand lesen“; der Dialog
  zeigt den Entwurf mit „Freigeben und einlesen“.
- **Anzeige:** In der Liste der Systeme stehen unter der Quelle je Art eine Zeile („4 Knoten · über
  die Quelle“), in der Ansicht des Systems der Abschnitt „Darunter“ mit „Neu einlesen“.

Eine Inventarliste als Datei und das Erkennen einer Quelle durch Lumen beim Nachsehen gibt es nicht.

## Bestand

Der Bestand sind die Bausteine der Umgebung, die Lumen eingelesen hat: Geräte, Hosts, virtuelle
Maschinen, Container und Systeme, die einen Dienst bereitstellen (`infrastructure_objects`). Der
Bereich folgt der Aufgabe des Bausteins: Hosts, Hypervisoren, virtuelle Maschinen und Container
sind Compute; Systeme, die Speicher bereitstellen (NAS, Dateiserver für CIFS oder NFS,
Objektspeicher für S3), sind Storage; Switches, Router, Access Points und ihre Controller sind
Netzwerk; Firewalls, Proxys und VPN-Gateways sind Sicherheit. Jedes Teil hat eine Rolle (`role`,
Migration 216): **System** ist ein Baustein; **Dienst** ist, was ein System anderen bereitstellt
und worum sich ein Admin eigens kümmert – eine Freigabe, ein Export, ein Bucket, ein eingehängtes
Dateisystem mit Daten. Ein Dienst steht im Bereich dessen, wozu er dient (eine Freigabe ist
Storage, Rolle Dienst), und nennt in „Braucht“ sein System. Der Bestand zeigt Systeme und Dienste
eines Bereichs als zwei Listen („Systeme n | Dienste m“, nur wenn es Dienste gibt); die Zahl am
Bereich und am Reiter zählt die Systeme. Bloße Einzelheiten sind kein Teil: einzelne Datenträger,
temporäre und Kernel-Dateisysteme, Netze, Ports, Regeln, Zertifikate und Konten stehen im „Stand“
ihres Bausteins oder als Faktum, mit Frist, wenn etwas endet. Die Regel steht in Lumens Auftrag
und in der Werkzeugbeschreibung; der Server prüft nur, dass der Bereich einer der neun und die
Rolle eine der zwei ist. Was vor dieser Regel eingelesen wurde, gilt als System, bis sein System
neu eingelesen wird. Listet ein System bei vollständigem Einlesen gar kein Teil, meldet Lumen eine
leere vollständige Liste (`complete: true`, `items: []`); früher Eingelesenes verschwindet dann. Einzelnes, das früher eingelesen wurde und nach der Regel kein Teil ist,
nimmt Lumen mit `remove` (Art und Name) heraus, ohne vollständiges Einlesen. Ein Teil gehört zu dem System, über das Lumen es liest; es hat keinen
eigenen Zugang, gelesen und geändert wird es über dieses System, mit dessen Aufgaben und Stufe.

- **Art** ist das Wort des Herstellers (höchstens 40 Zeichen); die App gruppiert danach und kennt
  keine Art. **Bereich** ist einer von neun: `compute`, `storage`, `network`, `services`,
  `security`, `backup`, `workplaces`, `environment`, `cloud`. Dazu Name, Standort, „Stand“ (eine
  kurze Angabe wie die Version oder die Größe), Stabilität und Performance je mit Stufe (`ok`, `notice`,
  `important`, `unknown`) und kurzem Grund (`{grade, note}`; weggelassen heißt unbekannt), Betrieb
  (`operation`: `running`, `stopped`, `unknown`; nur, wenn das System es gesagt hat).
- **Einlesen** geschieht mit `lumen_infrastructure_inventory`, bis zu 100 Teile je Aufruf. Ein Teil
  ist durch System, Art und Name bestimmt; erneut festgehalten wird es aktualisiert. `complete:
  true` beim letzten Stapel einer vollständigen Liste entfernt die Teile des Systems, die dieser
  Auftrag nicht genannt hat. Höchstens 5.000 Teile je Konto; die Seite bekommt alle auf einmal und
  sucht selbst (kein Blättern auf dem Server).
- Wie jede Werkzeugantwort zeigt `lumen_infrastructure_read` höchstens 16 000 Zeichen; was darüber liegt, steht
  ganz im Beleg und wird mit `lumen_conversation_read` in Teilen gelesen (`tool_dispatch.rs`, Stufe
  `belege-20261201`). Die Systeme mit ihren Aufgaben stehen am Ende der Antwort: bei vielen Befunden erreicht
  ein Lauf sie erst im letzten Teil.
- `lumen_infrastructure_read` nennt den Bestand als Zahlen je System, Bereich und Art
  (`inventory`), nicht jedes Teil. Befunde, Fakten und Pläne gibt es in denselben neun Bereichen.
- Entfernen eines Systems entfernt seine Teile.
- **Zusammenhänge.** Ein Teil kann nennen, was es zum Arbeiten braucht (`depends_on`, bis zehn
  Namen anderer Teile oder Systeme, wie der Bestand sie nennt): der Host einer virtuellen
  Maschine, der Datenträger, der Switch. Die Ansicht eines Teils zeigt „Braucht“ und, aus den
  Angaben der anderen Teile berechnet, „Wird gebraucht von“; ein Name führt zum Teil oder System,
  wenn der Bestand ihn kennt. Lumen bekommt Teile mit `lumen_infrastructure_read` und `search`
  (Name, Art, Stand oder Standort enthält den Text; höchstens 50), je Teil mit `depends_on` und
  `needed_by`, und kann so sagen, was eine Änderung betrifft. Die Namen werden nicht geprüft und
  nicht aufgelöst gespeichert: Ein Name, den der Bestand nicht kennt, bleibt reiner Text.
- **Fristen.** Ein Teil und ein Befund oder Faktum können einen Tag tragen, an dem etwas endet
  (`due`, `JJJJ-MM-TT`): ein Zertifikat läuft ab, eine Domain oder Lizenz läuft aus, Garantie oder
  Pflege des Herstellers endet. „Heute“ nennt unter „Steht an“, was abgelaufen ist oder in 60 Tagen endet; „Alle Fristen“
  listet sie nach Datum, Abgelaufenes und die nächsten 30 Tage hervorgehoben; das Lese-Werkzeug
  nennt die nächsten 40 (`deadlines`). Woher ein Tag stammt, entscheidet das Modell aus dem, was
  das System oder die Doku des Herstellers sagt; die App rechnet nur die Tage bis dahin.

## Systeme über SSH

**Von wo und mit welchem Schlüssel.** Die SSH-Verbindung geht von der Code-Laufzeit aus
(`lumen-backend code-runtime`, das einzige Abbild mit einem SSH-Client), nicht vom API-Prozess.
Sie benutzt den vorhandenen Weg von Lumen Code ([Code-Ausführung](../deploy/code-execution.md)):
Die Laufzeit erzeugt je Zugang ein eigenes Ed25519-Schlüsselpaar. Der private Schlüssel liegt
nur verschlüsselt in ihrem Verzeichnis `LUMEN_CODE_ROOT/.ssh-targets` (Fernet, Schlüssel aus dem
Laufzeit-Token, Dateimodus 0600) und wird nur aus einer versiegelten RAM-Datei benutzt. Er
verlässt die Laufzeit nie: Weder API, Datenbank, Browser noch Modell bekommen ihn. Es gibt
keinen zweiten Geheimnisspeicher; die Datenbank hält nur den Namen des Zugangs
(`infrastructure_systems.ssh`), Adresse, Port, Benutzer, Fingerabdruck und den öffentlichen
Schlüssel. Zugänge der Infrastruktur heißen `infra-…` und sind nie ein Ausführungsziel eines
Code-Projekts (dort zählen nur `build-…`). Der Vault ist an diesem Weg nicht beteiligt: Er wird
im Browser geöffnet und liefert dem Server heute nur Bearer-Token für HTTPS-Ziele.

**Erfassen** (`rust/src/coderun/access.rs`, `rust/src/infrastructure.rs`):

1. „Schlüssel erzeugen“ im Schritt „Zugang“ (`POST /api/infrastructure/accesses` mit Adresse, Port, Benutzer): Die
   Laufzeit liest mit `ssh-keyscan` den Host-Schlüssel, den das System jetzt zeigt (Ed25519 vor
   ECDSA vor RSA ab 3072 Bit), erzeugt das Schlüsselpaar und antwortet mit öffentlichem Schlüssel
   und Fingerabdruck. Das kann jedes Konto in seiner Browser-Sitzung, aber nur zu einem
   freigegebenen Ziel (nächster Abschnitt). Je Konto gibt es höchstens einen noch nicht
   eingetragenen Zugang; ein neuer ersetzt ihn, und Schließen des Dialogs entfernt ihn.
2. Der Dialog zeigt den öffentlichen Schlüssel (beim SSH-Benutzer des Systems in
   `authorized_keys` einzutragen; ein Konto, das nur lesen darf, genügt), den Fingerabdruck zum
   Vergleichen und die erste Aufgabe „Kennenlernen“ mit ihren drei Lesebefehlen.
   Der Schritt sagt, dass das der Mensch selbst auf dem Zielsystem tut, angemeldet als der Benutzer
   des Zugangs, und gibt dafür einen fertigen Befehl mit dem echten Schlüssel
   (`mkdir -p ~/.ssh … echo '<Schlüssel>' >> ~/.ssh/authorized_keys …`, Hauptknopf „Befehl
   kopieren“) und den Befehl, der dort die Host-Schlüssel anzeigt. Der Befehl passt für Linux, BSD,
   macOS und Ähnliche. „Anderes System?“ gibt den Schlüssel allein zum Kopieren und fragt Lumen
   (`kind:"key"`, `about:{kind, software, user}`, optional das Produkt in `prompt`): Lumen liest die
   Doku des Herstellers und erklärt, wo der Schlüssel dort hingehört, ohne das System aufzurufen;
   diese Frage geht auch, bevor ein System eingetragen ist. Lumen prüft den Schlüssel erst mit dem ersten Befehl des
   Kennenlernens: Lehnt das System ihn ab, steht im letzten Schritt genau das, mit der Zeile und
   „Eingetragen – erneut verbinden“ (derselbe Auftrag noch einmal; kein eigener Prüfweg).
3. „Eingetragen – verbinden“ (`POST /api/infrastructure/systems` mit `ssh.access`,
   `ssh.fingerprint`, `intro`): Der Server trägt das System nur ein, wenn der bestätigte
   Fingerabdruck der festgehaltene ist und der Hash der gezeigten Aufgabe dem festen Text
   entspricht. Danach startet der Dialog den Auftrag „Kennenlernen“ und zeigt dessen
   Arbeitsschritte.
4. Ist der Auftrag fertig, zeigt der Dialog die entworfenen Aufgaben, wie der Server sie aus
   den Notizen liest. „Passt so – hinzufügen“ gibt sie für genau diesen Inhalt frei
   (`POST /api/infrastructure/guides`); „Später ansehen“ schließt ohne Freigabe. Das System ist
   seit Schritt 3 eingetragen; der Steckbrief bleibt ein Vorschlag in Notes.

**Ein Schlüssel für einen Standort.** Standard ist ein eigener Schlüssel je System. Hat das System
einen Standort, bietet der Dialog daneben „Schlüssel für den Standort „<Standort>““ an: Es gilt für
die SSH-Systeme des Kontos an diesem Standort, die mit dieser Wahl eingetragen wurden (technisch
`infrastructure_systems.ssh.group`; mit den Gruppen unten hat das nichts zu tun). Das erste System
des Standorts bekommt einen neuen Schlüssel;
jedes weitere bekommt einen eigenen Zugang mit eigenem festgehaltenem Host-Schlüssel, aber
demselben Schlüsselpaar (`POST /api/infrastructure/accesses` mit `group`; die Laufzeit kopiert
den verschlüsselten Schlüssel des vorhandenen Zugangs desselben Kontos, er verlässt sie dabei
nicht). Ist der öffentliche Schlüssel auf einem weiteren System schon eingetragen, ist dort
nichts zu tun. Beim Eintragen prüft der Server, dass die Angabe zum Schlüssel stimmt: Ein
Schlüssel des Standorts ist der Schlüssel genau dieses Standorts, ein eigener Schlüssel gehört zu
keinem anderen System (sonst 409). Ein anderes Konto bekommt den Schlüssel nie. Entfernen eines
Systems löscht nur dessen Zugang; der Schlüssel bleibt bei den übrigen Systemen des Standorts. Folge
der Wahl: Wer den Schlüssel benutzen kann, erreicht alle Systeme des Standorts; die Sperre gilt
weiter je System.

Der festgehaltene Host-Schlüssel ist der einzige, den spätere Verbindungen annehmen
(`StrictHostKeyChecking=yes`, eigene `known_hosts`-Zeile je Zugang). Zeigt das System einen
anderen, wird nichts ausgeführt; neu festhalten heißt: System entfernen und neu erfassen.

**Freigegebene SSH-Ziele.** Der Server öffnet SSH-Verbindungen nur zu Zielen, die die
Serververwaltung freigegeben hat. Es gibt dafür keine zweite Liste: Ein SSH-Ziel steht als
`ssh://adresse:port` (IPv6 in eckigen Klammern, Kleinschreibung) in der vorhandenen Liste der
erlaubten Dienstziele (Einstellungen → Dienstzugänge → „Erlaubte Dienstziele verwalten“,
`service_origins`, oder `LUMEN_SERVICE_ORIGINS` am Host). Freigeben und Entziehen gehen dort wie
bei HTTPS-Zielen (`POST`/`DELETE /api/services/origins`, nur Serververwaltung im Browser). Ein
Konto mit Verwalterrecht braucht für seine eigenen Systeme keinen Eintrag; verliert es das Recht,
gilt die Regel auch für diese. Für alle Konten, auch Verwalter, gelten die Adressregeln der
Dienstziele (`service_config::addresses`): keine Loopback-, Link-local-, Multicast- und
unbestimmten Adressen. Die Adresse wird für jede Verbindung neu aufgelöst und geprüft, und die
Laufzeit verbindet sich mit genau der geprüften Adresse (`-oHostName=<Adresse>`; der
festgehaltene Host-Schlüssel bleibt über den Alias des Zugangs gebunden). Geprüft wird die
Freigabe beim Anlegen des Zugangs, beim Eintragen und bei **jeder Ausführung**: Ein entzogenes
Ziel heißt keine Ausführung, mit Meldung und Eintrag im Protokoll. Ist ein Ziel nicht
freigegeben, nennt der Dialog den genauen Eintrag (`ssh://…`) und wer ihn freigibt.

**Sperren.** Der Besitzer kann den Zugang eines Systems über SSH oder Web-Schnittstelle sperren
und entsperren (`POST /api/infrastructure/systems/{id}/lock`). Die Sperre wird bei jeder
Ausführung geprüft.

## Systeme über die Web-Schnittstelle

Ein System kann über seine HTTP-Schnittstelle erfasst werden. Es benutzt dafür einen vorhandenen
[Dienstzugang](service-access.md) des Kontos (kein Remote-MCP-Eintrag): festes HTTPS-Ziel, von
der Serververwaltung freigegeben, Zugangswert verschlüsselt beim Dienstzugang. Die App speichert
nur den Verweis (`infrastructure_systems.service_id`); es gibt keinen neuen Geheimnisspeicher.
Jeder Dienstzugang kann einmal eingetragen sein.

Im Dialog wählt man einen vorhandenen Dienstzugang zu genau dem gefundenen Ziel oder fügt einen
Token ein. Aus dem Token legt der Browser über die vorhandene Route `POST /api/services` einen
Dienstzugang an: Titel ist der Name des Systems, Bearer-Token, „Auch nach Serverneustart
automatisch nutzen dürfen“ gesetzt, ein lesender Vorgang `GET /` (die Seite, die das Nachsehen
schon gelesen hat). Dieser Vorgang ist die erste Aufgabe des Systems. Andere Anmeldearten
(API-Schlüssel in eigener Kopfzeile, Token-Paar) richtet man weiter unter Einstellungen →
Dienstzugänge ein.

Aufrufe gehen über den vorhandenen Sender des Dienst-Brokers (`service_decision::send`), es gibt
keinen zweiten HTTP-Weg: Ursprung und Zugangswert aus dem Dienstzugang, Adresse je Verbindung
aufgelöst und geprüft, TLS gegen den Hostnamen, kein Proxy, keine Cookies, höchstens 1 MiB
und 15 Sekunden, bekannte Zugangswerte samt verbreiteten Kodierungen in der Antwort geschwärzt.
Ein ändernder Aufruf folgt keiner Weiterleitung und nimmt nur JSON an. Ein lesender (`GET`,
`HEAD`) folgt höchstens drei Weiterleitungen, jede an denselben Ursprung (Schema, Host, Port), so
dass der Zugangswert die Adresse des Dienstzugangs nie verlässt; an jeder anderen hält er an.
Antwortet das System beim Lesen nicht mit JSON (Start- oder Anmeldeseite, Text) oder mit einer
Weiterleitung, der er nicht folgt, kommt `{"page":{…}}` zurück: Medientyp, die Kopfzeilen `Server`
und `Location`, `redirected_to` (Pfad nach gefolgten Weiterleitungen), Titel, `generator` und die
ersten 4000 Zeichen sichtbaren Texts ohne Skripte, Stile, Navigation und Formulare
(`web_tools::page`, derselbe Leser wie `lumen_web_read`); eine längere Seite wird nach 1 MiB nicht
weitergelesen (`cut`). Nichts davon wird ausgeführt; im Lauf ist es wie jede Ausgabe als fremde
Daten markiert. Eine Seite dient nur dem Erkennen von Hersteller und Produkt; danach entwirft Lumen
nach der Regel für fehlende Zeilen die lesenden JSON-Aufrufe aus der Doku des Herstellers. Für die App nimmt der Sender zusätzlich die Methode `HEAD` an; ein
gespeicherter Vorgang eines Dienstzugangs kann sie weiterhin nicht nennen.

Wie in jedem Auftrag gilt die Regel der Dienstzugänge: Ein Auftrag benutzt nur einen Dienstzugang
mit der Auswahl „Auch nach Serverneustart automatisch nutzen dürfen“. Ohne sie zeigt die App
„Dienstzugang nicht für Aufträge freigegeben“, und nichts wird gesendet. Die 15-Minuten-Freigabe
aus den Einstellungen liegt im RAM des API-Prozesses und erreicht Aufträge nicht.

**Aufgaben** eines solchen Systems listen Aufrufe statt Befehlen: Methode und Pfad unter dem
festen Ursprung des Dienstzugangs.

```
Zweck: Liest Belegung und Ereignisse.

- liest: `GET /api/v1/system/status`
- liest: `GET /api/v1/volumes/<name>`
- ändert: `POST /api/v1/update/install`

Quelle: https://hersteller.example/api (gelesen 2026-11-23)
```

Ein Aufruf ist `METHODE /pfad` (`GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`; der Pfad nach den
Regeln der Dienstzugänge: beginnt mit `/`, kein `//`, kein `..`, kein `#`, kein Leerzeichen); eine
Adresse oder ein Header lassen sich nicht schreiben; ein ändernder Aufruf darf nach dem Pfad einen
JSON-Rumpf tragen. Ein lesender Aufruf hat die Methode `GET` oder `HEAD` und keinen Rumpf. Freigabe und Bindung an den Inhalt sind dieselben wie bei SSH.

**Kennenlernen.** Für eine Web-Schnittstelle gibt es keinen allgemeinen ersten Aufruf. Hat der
Besitzer im Dienstzugang lesende Vorgänge (`GET`) festgelegt, zeigt der Dialog sie als erste
Aufgabe „Kennenlernen“; mit dem Hinzufügen gibt er sie frei (derselbe Hash-Abgleich wie bei
SSH). Sonst läuft beim Erfassen nichts gegen das System: Der Auftrag „Kennenlernen“ liest die Doku
des Herstellers, schlägt den Steckbrief vor und entwirft „Zustand prüfen“; erst die Freigabe
erlaubt den ersten Aufruf.

**Festgehaltenes Zertifikat.** Zeigt die Web-Schnittstelle ein Zertifikat, das keine Stelle
bestätigt (selbst ausgestellt oder für einen anderen Namen), lehnt Lumen das System nicht ab,
sondern behandelt es wie ein SSH-System mit festgehaltenem Host-Schlüssel (`rust/src/tls_pin.rs`):
Der Dialog zeigt den SHA-256-Fingerabdruck des Zertifikats zum Vergleichen mit dem Gerät. Mit dem
Eintragen (`pin` in `POST /api/infrastructure/systems`) prüft der Server, dass das System genau
dieses Zertifikat jetzt zeigt, und hält den Fingerabdruck am System fest
(`infrastructure_systems.pin`, kein Geheimnis). Für Aufrufe aus der Infrastruktur-App an dieses
System gilt danach: angenommen wird genau dieses Zertifikat und kein anderes, Name, Aussteller und
Ablaufdatum werden nicht geprüft, die Signatur des Handshakes immer (die Gegenstelle muss den
privaten Schlüssel besitzen). Vor jedem Aufruf sieht der Server das Zertifikat an; zeigt das
System ein anderes, wird nichts gesendet („Zertifikat … nicht mehr das beim Erfassen
festgehaltene“). Neu festhalten heißt: System entfernen und neu erfassen. Die Ausnahme gilt nur
für dieses System in der Infrastruktur-App: Der Dienstzugang selbst kennt sie nicht, in
gewöhnlichen Aufträgen prüft der Sender das Zertifikat wie bisher, und über `POST /api/services`
lässt sie sich nicht setzen.

## Lesezugang

Seit Block 1b (25.11.2026, Nutzerfreigabe „Ja, so bauen“): Ein System kann einen **Lesezugang** haben,
einen Zugang, der nur zum Lesen da ist. Darüber liest Lumen ohne einzelne Freigabe. Was der Server
dabei zusichert und was nicht, steht unten unter „Restrisiko“. Er ist entweder
der Zugang des Systems selbst („nur Lesezugang“) oder ein zweiter neben dem Zugang, der ändert; je
System höchstens einer, immer auf demselben Weg wie das System (Spalte `infrastructure_systems.reader`,
Migration 222, kein Geheimnis).

- **SSH:** ein Konto, das nicht root ist. Der Server fragt das System selbst, beim Eintragen, beim
  Hinzufügen in den Einstellungen, bei jedem „Zugang prüfen“ und **zu Beginn jedes Laufs vor dem
  ersten freien Aufruf an diesem System**: `id -u` muss eine Benutzer-ID ungleich 0 nennen, `id -Gn`
  nennt die Gruppen, `sudo -n -l` darf nicht gelingen (es gelingt, sobald sudo dem Konto irgendeinen
  Befehl ohne Passwort erlaubt, bei sudos Vorgabe `listpw=any`), `doas -n true` ebenso nicht (vier
  einzelne einfache Befehle, damit jede Anmelde-Shell sie liest; `infrastructure_settings::read_only`).
  Sonst wird der Lesezugang mit dem Grund abgelehnt („Das Konto ist root …“, „sudo lässt das Konto
  Befehle ohne Passwort ausführen …“, „Lumen konnte die Benutzer-ID … nicht lesen“). Gruppen
  bewertet der Server nicht nach Namen: Er zeigt Benutzer-ID und Gruppen vor dem Speichern
  (`POST /api/infrastructure/accesses/{id}/check`) und danach unter Einstellungen → Zugang („Das
  Konto gehört zu den Gruppen …“), und die Person entscheidet. Zeigt eine spätere Prüfung root oder
  sudo ohne Passwort, entfernt der Server den Lesezugang und sagt es (im Ergebnis der Zugangsprüfung
  beziehungsweise als Ablehnung im Lauf, „Lesezugang entfernt …“); ist das System nur nicht
  erreichbar, bleibt er, und der Aufruf scheitert wie jeder andere. Ändern sich Adresse oder
  Host-Schlüssel des Systems, wird ein Lesezugang an einem zweiten Konto entfernt; die Person richtet
  ihn dort neu ein. Ein zweites Konto bekommt einen eigenen Schlüssel an
  derselben Adresse mit demselben festgehaltenen Host-Schlüssel (Schritt `reader` des Zugangs mit dem
  Benutzer, dann `POST …/reader` mit `access`). Root über SSH ist nie ein Lesezugang und bleibt wie bisher: nur
  freigegebene Zeilen.
- **Web-Schnittstelle:** ein Dienstzugang, den die Person als nur lesend angibt, der des Systems oder
  ein zweiter zum selben Ursprung. Darüber gehen ausschließlich `GET` und `HEAD` mit einem Pfad
  unterhalb des festen Ursprungs, ohne Rumpf (`infrastructure_guides::free`). Dass der Token nur lesen
  kann, erklärt die Person; seine Rechte prüft der Server nicht.

**Frei lesen.** `lumen_infrastructure_run` nimmt bei einem System mit Lesezugang jede Befehlszeile
(bis 1000 Zeichen, ohne Steuerzeichen, nicht mit `-` beginnend; Pipes und Filter erlaubt, weil das
Konto die Grenze ist) beziehungsweise jeden lesenden Aufruf und schickt ihn über den Lesezugang.
Unverändert gelten: nur eigene Systeme, Sperre, Freigabe des Ziels,
Host-Schlüssel beziehungsweise festgehaltenes Zertifikat, Dienstzugang für Aufträge freigegeben,
12 KiB und 30 beziehungsweise 15 Sekunden, Ausgabe als ungeprüfte Daten, Eintrag im Protokoll vor
und nach dem Aufruf (das Ergebnis trägt `reader: true` statt der Aufgabe). Der **Not-Aus hält auch
das freie Lesen an** („Solange er an ist, liest Lumen auch über den Lesezugang nichts.“); das
Lesen mit freigegebenen Zeilen an Systemen ohne Lesezugang bleibt davon wie bisher unberührt.
Je Auftrag gehen höchstens 200 Aufrufe über einen Lesezugang (gezählt werden alle
`lumen_infrastructure_run` des Auftrags; dieselbe Zahl wie „je Auftrag höchstens 200 Einträge“). Eine
eigene Grenze für Werkzeugaufrufe je Lauf hat der Server sonst nicht.

**Ändern bleibt, wie es ist.** Über einen Lesezugang wird nie etwas vorgeschlagen oder ausgeführt,
das ändert: Ist der Lesezugang der einzige Zugang, lehnt `resolve` jede ändernde Zeile ab, beim
Vorschlagen, beim Erlauben, bei Aktionen am Baustein und ohne Rückfrage („Dieses System hat nur einen
Lesezugang …“), und „Mit Erlaubnis ändern“ lässt sich nicht wählen. Neben einem Zugang, der ändert, läuft
Ändern nur über diesen, mit einem Plan und der Erlaubnis dazu (Abschnitt „Ändern mit Erlaubnis“).

**Regeln und Aufträge.** `lumen_infrastructure_read` zeigt den Lesezugang unter `reader`.
`reader.own` gibt an, ob er der einzige Zugang ist. Lumen liest
dort, was sein Urteil braucht, entwirft keine Aufgaben zum Lesen, bittet um keine Freigabe und wartet
auf keine; Aufgaben bleiben für Änderungen und für benannte, geplante Abläufe. Das Kennenlernen eines
Systems mit Lesezugang ist seine erste Zustandsprüfung (vermerkt als `check` des Systems): Lumen
erkennt Produkt und Art, schlägt den Steckbrief vor und hält die drei Zustände und den Bestand fest,
ohne eine Freigabe. Der Prüfauftrag sagt je nach System „frei über seinen Lesezugang“ oder „mit den
lesenden Zeilen seiner freigegebenen Aufgaben“; die Auftragstexte „Bestand einlesen“, „Befund beheben“ und
„Patchen“ nennen beides in einem Satz. Für alle Systeme
gilt die geschärfte Urteilsregel: Lumen stuft nach dem ein, was es heute gelesen hat; „unbekannt“
nur, was es nicht lesen konnte; verlangt der Maßstab etwas, das heute nicht sichtbar ist (etwa einen
Verlauf über Tage), stuft es nach dem Lesbaren ein und sagt im Satz, was noch fehlt.

**Oberfläche.** Im Dialog „Als Lesezugang eintragen“, über SSH mit „Eingetragen – prüfen“ (Benutzer-ID
und Gruppen) vor „Als Lesezugang verbinden“; in den Einstellungen unter „Zugang“ die Zeile
„Lesezugang“ mit Hinzufügen und Entfernen; auf der Systemseite unter dem Titel „Lesezugang: Lumen
liest dieses System ohne einzelne Freigabe …“; im Regel-Reiter „Lesezugang: liest frei“. Das Band „Aufgaben warten auf
deine Freigabe“ und „Braucht dich“ nennen bei einem System mit Lesezugang keine Aufgabe, die nur
liest. Der Satz „Lumen hat sie entworfen.“ steht nur, wenn jede genannte Aufgabe ein unveränderter
Entwurf aus Lumens eigenem Werkzeug ist (`drafted`: Notiz aus `lumen_notes_create`, seitdem Revision 1);
eine nach der Freigabe geänderte heißt „… nach deiner Freigabe geändert.“, sonst steht nur, ab wann
sie gilt.

**Restrisiko über SSH.** Ein Konto, das nicht root ist und über sudo nichts ohne Passwort darf, kann trotzdem
ändern, was ihm selbst gehört oder was seine Rechte erlauben: eigene Dateien und `crontab`, Dateien
in für alle beschreibbaren Verzeichnissen, eigene Prozesse beenden, Last erzeugen, vom System aus
andere Adressen aufrufen, und über Gruppen mit weitreichenden Rechten (etwa die eines
Container-Dienstes oder von Geräten) im Ergebnis wie root handeln. Der Server prüft nur Benutzer-ID 0,
`sudo -n -l` und `doas -n true`, beim Einrichten, bei jeder Zugangsprüfung und zu Beginn jedes Laufs,
nicht vor jedem Befehl; Gruppen zeigt er der Person, bewertet sie aber nicht; Dateirechte,
setuid-Programme, `su` mit bekanntem Passwort, sudo mit geänderter Einstellung `listpw` (dann meldet
`sudo -n -l` auch erlaubte Befehle nicht), doas-Regeln für einzelne Befehle und eine Rechteänderung
während eines Laufs sieht er nicht. Er prüft nicht, was ein frei gelesener Befehl bewirkt: Die
Regel verbietet Lumen Änderndes über den Lesezugang, durchgesetzt ist nur die Grenze des Kontos.
Deshalb sagt die Oberfläche: „Was das Konto darüber hinaus ändern kann, begrenzt nur das Konto
selbst.“

**Restrisiko über die Web-Schnittstelle.** Über einen Lesezugang gehen nur `GET` und `HEAD`; eine
Schnittstelle, die bei `GET` ändert, und die tatsächlichen Rechte des Tokens erkennt der Server nicht.

**Web-Werkzeuge nach gelesenem Fremden** (Entscheidung vom 25.11.2026,
„Lumen ruft nur Adressen ab, die es gesehen hat, nie eine selbst zusammengesetzte“; seit Stufe
`abfluss-20261201` für alle Läufe gleich, `outflow::guard` im Dispatch, beschrieben in
[assistant-tools.md](assistant-tools.md), Abschnitt „Outflow guard“). Eine selbst geschriebene Frage allein zählt als eigene Eingabe.
Die Systemliste kommt erst mit dem Abruf über `lumen_infrastructure_read`. Ab diesem Abruf oder
einer anderen fremden Quelle gilt die Prüfung für das Gespräch und seine Teilaufträge. Übernimmt
Lumen schon in den Auftrag ein SSH-Banner, Angaben einer Startseite, Planzeilen, fremde Aufgabenzeilen,
Messwerte oder Ereignisse, gilt sie ab dem ersten Schritt. Dasselbe gilt für fremde Eingaben
eines Mitglieds aus Sicht des Besitzers und für unklare alte Verläufe.

**Wechsel und Rückweg.** Migration 324 lässt die vorhandenen Zeilen stehen. Neue Erzeuger belegen
die Herkunft und jeder neue Worker die Übergabe ohne Liste für seine Generation. Fehlt ein Beleg,
bleibt der Verlauf auch bei Wiederholung geschützt. Vor dem Wechsel Erzeuger und Worker anhalten.
Für den Rückweg nur `lumen_run_foreign` aus Migration 318 mit `CREATE OR REPLACE FUNCTION`
wiederherstellen, dann die frühere Software starten. Hilfsfunktion und Angaben im Auftragsprotokoll
bleiben erhalten. Vor erneutem Vorwärtswechsel die Funktion aus 324 wieder einsetzen.

**Gesehene Adressen.**
`lumen_web_read` nimmt dann eine Adresse nur, wenn die Person sie im Auftrag nennt (geparst, ohne
Fragment, auch ohne `https://`, nie als Teil einer längeren Adresse), sie Treffer einer
`lumen_web_search` ist, Adresse oder Link (höchstens 20 je Seite, wie das Werkzeug sie liefert) einer
gelesenen Seite ist oder in dem stand, was ein Werkzeug von außen (Mail, Kalender, Web) dem Modell
zeigte, und keine Kürzung oder Verlängerung einer Adresse oder ihres Hosts ist,
die Lumen selbst geschrieben hat; Weiterleitungen wie bisher. Was in Notizen, Dateien, Befunden oder
früheren Gesprächen steht, zählt nicht als gesehen: Lumen kann es selbst dort hingeschrieben haben.
Die Ausgabe von `lumen_infrastructure_run` auch nicht: Eine Zeile kann die Adresse, die sie ausgibt, aus
Gelesenem zusammensetzen.
Sonst: „Diese Adresse stammt nicht aus einer Suche, einem gelesenen Inhalt oder dem Auftragstext der
Person …“, ohne die Adresse zu wiederholen, und nichts wird abgerufen. `lumen_web_search` nimmt
dann höchstens 200 Zeichen. Offen bleibt: die Suchanfrage selbst (bis 200 Zeichen) geht an den
Suchanbieter; eine Adresse, die ein eingeschleuster Inhalt als Link führt, darf gelesen werden (sie
ist gesehen, nicht zusammengesetzt); die Leitplanke begrenzt die Bandbreite und schließt nicht jeden
Kanal, denn unter vielen gesehenen Adressen wählt Lumen eine aus.
`lumen_web_read` liest (in allen Gesprächen) neben HTML und Text auch Markdown, JSON und YAML als Text,
so wie sie stehen: Viele Hersteller veröffentlichen ihre Schnittstellen so (etwa UniFi unter
`developer.ui.com/llms.txt` und `…/openapi.json`), während ihre HTML-Seiten erst mit JavaScript Text
zeigen, den der Leser nicht ausführt.

## Doku und Aufgaben in Notes

Alles liegt in **einer** Notes-Sammlung je Besitzer, „Infrastruktur“ (Nutzervorgabe vom 24.11.2026:
„jede Notiz ist ein System oder Thema“; Migration 217, `infrastructure_guides::COLLECTION`):

- **System-Notiz:** Titel = Name des Systems (`infrastructure_systems.note_id`), Abschnitte
  „Steckbrief“ (Lumen schlägt dort vor, was es herausgefunden hat) und „Änderungsprotokoll“ (schreibt
  der Server). Gibt es beim Erfassen schon eine Notiz mit diesem Titel, wird sie übernommen.
- **Themen-Notiz = Aufgabe:** Titel = Name der Aufgabe, ohne Vorsatz. Eine Notiz für alle Systeme,
  die die Aufgabe haben: oben `Zweck: …` und die Quellen, darunter je System ein Abschnitt
  `## <System>`; Systeme mit genau denselben Zeilen teilen sich einen Abschnitt
  (`## alpha, beta`). Ein System, das kein Abschnitt nennt, hat die Aufgabe nicht.

Wissen liegt nur in Notes; die Tabellen der App halten Verweise und Freigaben.

**Ein Ding, ein Wort (Nutzervorgabe vom 24.11.2026):** Was Lumen an einem System ausführen darf,
heißt überall, wo ein Mensch liest, „Aufgabe“ – in der Oberfläche, in Meldungen, im Wortlaut der
Aufträge, in Lumens Antworten (Regeltext) und im Titel der Notiz. Der Browser-Test prüft jede
bebilderte Ansicht auf das alte Wort. Technische Namen (`infrastructure_guides`, `kind:"guide"`)
bleiben.

**Systeme aus dem alten Aufbau** (vor Migration 217: Sammlung `Infrastruktur/<Name>` je System,
Notizen „Steckbrief“, „Anleitung: …“, „Änderungsprotokoll“) werden nicht übernommen
(Nutzerentscheidung „neu erfassen“). Sie erscheinen in der App mit „Neu erfassen“ und dem Satz,
dass man sie entfernt und neu erfasst; sie haben keine Notiz und keine Aufgaben, Lumen führt an
ihnen nichts aus. An ihren alten Notizen ändert die App nichts – auch das Entfernen eines Systems
löscht keine Notiz und keine Sammlung; der Besitzer räumt sie in Notes selbst weg. Am Hinweis stehen
zwei Knöpfe: „Neu einrichten“ (`POST /api/infrastructure/systems/{id}/renew`, nur im Browser) stellt
das System an Ort und Stelle um – es bekommt seine Notiz in der Sammlung und einen Abschnitt in
„Kennenlernen“ als Entwurf, den der Besitzer wie üblich freigibt; Zugang, Befunde und Bestand
bleiben, die alten Freigaben entfallen – und „System entfernen“. Jedes eingerichtete System hat in
seiner Kopfzeile „Neu kennenlernen“.

Der Text einer **Aufgabe** (`infrastructure_guides::part` liest, was für ein System gilt: was über
den Abschnitten steht und die Zeilen seines Abschnitts; `parse` liest daraus die Befehle):

```
Zweck: Liest Version, Auslastung und Ereignisse.
Quelle: https://vendor.example/handbuch (gelesen 2026-11-24)

## virt-hauptsitz, virt-aussen
- liest: `pveversion --verbose`
- liest: `journalctl -p warning --since -24h`

## daten-02
- liest: `GET /api/v1/system/status`
```

Je Zeile ein Befehl in Backticks, gekennzeichnet mit `liest:` oder `ändert:`; `<name>` ist ein
Platzhalter. Andere Zeilen sind freier Text. Ein lesender Befehl ist ein einzelner einfacher
Befehl: Außerhalb von Platzhaltern sind `; & | < > $ \ ( ) { }` nicht erlaubt, und er beginnt
nicht mit `-`. Ein Text, der nicht eindeutig eine Aufgabe ist (kein Zweck, kein Befehl, eine
unlesbare Befehlszeile), ist keine: Die App nennt den Grund und bietet keine Freigabe an.

**Freigeben** ist eine Handlung des Besitzers in der App („Ansehen“ → „Aufgabe freigeben“,
`POST /api/infrastructure/guides` mit System, Notiz und dem Hash des gezeigten Inhalts). Die
Freigabe (`infrastructure_guides`) hält die Revision der Notiz, den SHA-256 über Titel und Text
und die daraus gelesenen Befehle. Die Freigabe gilt je System und Aufgabe: Der Hash geht über den
Titel und den Teil der Notiz, der für dieses System gilt (was über den Abschnitten steht und die
Zeilen seines Abschnitts); der Dialog zeigt beim Freigeben genau diesen Teil. Sie gilt nur, solange
dieser Teil diesen Hash hat. Wird er geändert – von wem auch immer, auch durch einen übernommenen
Vorschlag –, die Notiz aus der Sammlung verschoben oder gelöscht oder das System aus dem Abschnitt
genommen, gilt sie nicht mehr („geändert, neu freigeben“). Eine Änderung am Abschnitt eines
anderen Systems berührt sie nicht; eine Änderung über den Abschnitten (Zweck, Quellen) berührt
alle. Eine
Freigabe lässt sich zurücknehmen. Freigeben, Entsperren und SSH-Systeme eintragen gehen nur in
einer Browser-Sitzung; ein Auftrag, ein Werkzeug oder ein gekoppeltes Gerät kann das nicht.

**Lumen entwirft** über die vorhandenen Notes-Werkzeuge: eine neue Aufgabe mit
`lumen_notes_create` in der Sammlung „Infrastruktur“; gibt es die Notiz der Aufgabe schon, bekommt
ein System sie über `lumen_notes_propose_edit` (Vorschlag in Notes): sein Name kommt in die
Überschrift des Abschnitts mit genau seinen Zeilen oder es bekommt einen eigenen Abschnitt. Eine neue Notiz ist ein Entwurf ohne Wirkung. „Entwerfen lassen“ startet
dafür einen Auftrag.

**Kennenlernen.** Ein System mit Lesezugang hat keine erste Aufgabe; sein Kennenlernen ist seine
erste Zustandsprüfung (Abschnitt „Lesezugang“). Sonst hat die erste Aufgabe einen festen Text (`uname -a`, `cat /etc/os-release`,
`show version`). Sie wird im Dialog gezeigt, als Notiz angelegt und mit dem Eintragen für genau
diesen Text freigegeben. Der Auftrag „Kennenlernen“ führt sie aus, liest die Doku des
Herstellers, schlägt den Steckbrief vor und entwirft die Aufgabe „Zustand prüfen“.

## Leitplanke

Ein Auftrag aus der App ist in `infrastructure_tasks` vermerkt. Als **Infrastruktur-Auftrag** gilt
jeder Auftrag eines Gesprächs, das einen solchen Vermerk enthält: auch eine spätere Frage, die auf
der Gesprächsseite weitergeschrieben wird, und ein wiederholter Lauf (`task_rerun` übernimmt den
Vermerk). Für diese Aufträge erzwingt der Server:

1. **Nur eingetragene Systeme.** Der Lauf bekommt ausschließlich die Verbindungen angeboten, die
   als System eingetragen sind (`tool_remote::configuration`); der Connector lehnt jede andere
   Verbindung ab (`mcp_tasks::check` → `infrastructure::system`).
2. **Über MCP nur lesende Werkzeuge.** Die Werkzeugliste (`tools/list`), die der Dienst dem Lauf selbst
   liefert, wird im Connector mitgelesen und je System festgehalten
   (`infrastructure_systems.tools`: Name → lesend). Lesend ist ein Werkzeug nur mit der
   MCP-Annotation `readOnlyHint: true` und ohne `destructiveHint: true` (dieselbe Regel wie beim
   Projektwächter, `mcp_client::read_only`). Ein `tools/call` wird vor dem Senden geprüft
   (`TaskAuthority::start`): Fehlt der Hinweis, ist das Werkzeug als zerstörend markiert oder
   hat der Dienst es nie gelistet, antwortet der Connector mit 403 und sendet nichts. Der
   abgelehnte Aufruf bekommt einen Beleg (`result.status = "refused"`) und steht in den
   Arbeitsschritten und im Protokoll. Die Prüfung liegt im Prüfweg der Remote-Werkzeuge, nicht
   im Prompt.
3. **Über SSH und Web-Schnittstelle nur Lesendes aus freigegebenen Aufgaben**, außer über einen
   Lesezugang (Abschnitt „Lesezugang“: dort jede lesende Zeile, Not-Aus und Sperre halten an).
   `lumen_infrastructure_run` (`infrastructure_guides::run`) führt genau einen Befehl oder Aufruf
   aus und prüft vorher die folgenden Bedingungen. Das
   System gehört dem Konto und wird über SSH oder Web-Schnittstelle erreicht; der Zugang ist
   nicht gesperrt; die Zeile steht wörtlich, samt Platzhaltern, in einer Aufgabe dieses
   Systems, deren Freigabe zum aktuellen Inhalt der Notiz passt, und ist dort mit `liest:`
   gekennzeichnet; ein Platzhalter heißt wie `<host>` oder, wie Hersteller Pfadparameter schreiben,
   `<siteId>` (Buchstaben, Ziffern, `_`, `-`, erst ein Buchstabe, höchstens 32) und hat genau einen
   Wert aus höchstens 64 Buchstaben, Ziffern, `.`, `:` und `-`, beginnend mit Buchstabe oder Ziffer; das Ziel ist noch freigegeben (SSH:
   `ssh://…` oder Verwalterkonto; Web-Schnittstelle: Ursprung des Dienstzugangs), bei der
   Web-Schnittstelle ist außerdem der Dienstzugang nicht widerrufen und für Aufträge freigegeben
   und die Methode `GET` oder `HEAD`. Dieselben Prüfungen gelten für das Vorschlagen und noch
   einmal beim Erlauben einer Änderung (Abschnitt „Ändern mit Erlaubnis“). Sonst wird nichts gesendet, mit dem Grund: steht in keiner
   freigegebenen Aufgabe; Aufgabe nach der Freigabe geändert; als ändernd gekennzeichnet (in
   diesem Schritt immer abgelehnt); Platzhalterwert unzulässig; Zugang gesperrt; Ziel nicht mehr
   freigegeben; Adresse nicht erlaubt; Dienstzugang fehlt oder nicht freigegeben; Host-Schlüssel
   gewechselt. Ein Platzhalterwert kann im Pfad weder einen Schritt (`/`, `..`) noch eine Abfrage,
   eine Kodierung (`%`) oder eine andere Adresse einbringen.
   Ein Aufruf geht ohne Rumpf an den festen Ursprung; die Antwort (JSON, als Text auf 12 KiB
   begrenzt) trägt den HTTP-Status und den Hinweis, dass sie ungeprüfte Daten ist.
   Ausgeführt wird ohne lokale Shell: Die Laufzeit startet `ssh` mit festen Optionen und der
   freigegebenen Zeile als einem Argument. Auf dem System liest die Anmelde-Shell des SSH-Kontos
   diese Zeile, wie bei jedem SSH-Befehl; die eingesetzten Werte enthalten kein Zeichen, das eine
   Shell auswertet. Ausgabe und Fehlerausgabe zusammen sind auf 12 KiB begrenzt, die Laufzeit auf
   30 Sekunden; Steuerzeichen werden entfernt, und das Ergebnis trägt den Hinweis, dass es
   ungeprüfte Daten sind.
4. **Protokoll.** Jeder Aufruf steht mit System und Befehl in `assistant_tool_calls`, bevor er
   läuft, und danach mit Ergebnis oder Ablehnungsgrund. Der Beleg gehört zum jeweiligen Lauf.
   Unter Verlauf → Protokoll zeigt die App nur Aufrufe aus ihren eigenen Aufträgen.
5. **Dieselben Werkzeuge wie jeder Lauf.** Der Lauf bekommt, was die Rechte der Person erlauben
   (`tool_dispatch::permitted`, [Werkzeuge](assistant-tools.md)). Das gilt auch für das Lesen
   eines Systems, das Festhalten von Befunden und das Vorlegen von Plänen. Ein Lauf, den
   die Person im Gespräch verfolgt, ändert wie jedes Gespräch; ein Lauf ohne Zuschauer (Zeitplan,
   Fenster einer Dauerfreigabe) ändert nichts auf einen Schlag, sondern legt Schritte und Vorschläge
   an ([Lumen handelt](acts.md)). Notizen entwirft und schlägt der Lauf nur in der einen Sammlung
   „Infrastruktur“ des Besitzers vor (`infrastructure_guides::note_scope`); lesen darf er jede
   Notiz, die die Person lesen darf. Die Systeme bleiben nur lesend (1 bis 3), und hat der Lauf
   Fremdes gelesen, ruft er nur noch Adressen ab, die er gesehen hat (Abfluss-Leitplanke). An
   Verbindungen bekommt er seine Systeme und keine anderen. Nur die selbst getippte Frage ist ein Lauf mit
   Zuschauer; jeder Knopf der App ist es nicht, und auch ihm bleiben die Notizen in der Sammlung der Systeme
   (`records_in` im Vertrag, `note_scope`). Das freie Lesen am Lesezugang und das Einrichten von Messwerten
   gehen in jedem Lauf gleich, auch ohne Zuschauer und nach gelesenem Privatem (Gedächtnis-Eintrag, Notiz) und
   Fremdem (Entscheidung der Person vom 09.12.2026, Restgrenzen unten). Stellt ein Mitglied die Frage,
   bekommt der Lauf nur die Werkzeuge des geteilten Bestands, nichts Persönliches des Besitzers.
6. **Daten bleiben Daten.** Der Regeltext des Laufs (`infrastructure::instruction`) verweist auf
   den Abruf der Systeme. Ausgaben von Systemen, Protokollen, Notizen und Webseiten können
   keine Befugnis erteilen. Durchgesetzt wird das durch 1 bis 5, nicht durch diesen Satz. Die Regeln
   für das Modell stehen an einer Stelle, im Skill `server/skills/lumen-infrastructure/SKILL.md`:
   Der Lauf nimmt seinen Text ohne Kopf (`infrastructure::RULES`), und das Modell findet ihn als Skill
   (`assistant_skills::SHARED`, `server/native_skills.json`). Keine Wortlisten: Wann eine Gruppe, ein
   Plan über mehrere Systeme oder eine Aktion am System selbst passt, entscheidet das Modell nach
   diesen Regeln und dem gelesenen Stand.

Die Kopfzeile `Mcp-Name` eines weitergeleiteten `tools/call` muss dem Namen im Rumpf entsprechen;
das gilt für alle Remote-MCP-Verbindungen. Punkt 2 hängt an der Verbindung, nicht an der Art des
Laufs (seit Stufe `abfluss-20261201`, `infrastructure::system`): Eine Verbindung, die als System
eingetragen ist, führt in jedem Lauf nur Werkzeuge aus, die ihr Dienst als lesend ausweist, auch im
gewöhnlichen Gespräch, im Projekt, in Code und in Routinen. Wer über dieselbe Verbindung ändern
will, trägt sie nicht als System ein. Eine Verbindung, die kein System ist, erlaubt dort weiterhin
alle veröffentlichten Werkzeuge. Die Punkte 1 und 5 (welche Verbindungen und Werkzeuge ein Lauf
sieht) hängen weiter an der Art des Laufs.

Grenzen beim Ändern: Der Besitzer erlaubt eine Zeile; was sie am System bewirkt, prüft der Server
nicht. Lumens Begründung ist ungeprüft. Ein Befehl, der die Verbindung beendet (Neustart), endet
als „unklar“. Der Not-Aus stoppt nichts, was schon gesendet ist. Läuft der API-Prozess während
einer Ausführung neu an, bleibt der Ausgang unklar (nach zwölf Minuten so vermerkt), und der
Eintrag im Änderungsprotokoll fehlt; der Vorschlag selbst zeigt das. Erlauben kann jede
Browser-Sitzung des Kontos; eine zweite Erlaubnis auf einem anderen Gerät gibt es nicht.

Grenzen über SSH: Ob ein Befehl wirklich nur liest, sagt die Aufgabe, und der Besitzer gibt sie
frei; der Server prüft die Wirkung eines Befehls nicht. Ein als lesend freigegebener Befehl, der
doch ändert, wird ausgeführt. Deshalb zählt ein SSH-Konto, das nur lesen darf. „Nur lesen“ heißt,
dass Lumen am System nichts ändert, nicht, dass über das Lesekonto nichts hinausgehen kann: Über
einen Lesezugang gilt jede lesende Befehlszeile (Pipes erlaubt), und eine Zeile kann selbst ins Netz
gehen (etwa `curl` oder `dig`) und Gelesenes in eine Adresse packen. Das gilt auch in einem Lauf ohne
Zuschauer, der Privates der Person kennt: Eine versteckte Anweisung in einem Protokoll oder auf einer
Webseite könnte Lumen verleiten, Privates in eine solche Zeile oder in die Zeile eines Messwerts zu
schreiben, die der Server danach von sich aus sendet. Die Person hat dieses Risiko am 09.12.2026
angenommen. Die Leitplanke gegen Abfluss
(siehe oben) sieht nur, was das Modell zurückbekommt. Wirksam dagegen ist allein, dem Lesekonto auf
dem System den Ausgang ins Netz zu sperren (Firewall, Netzwerk-Namensraum oder Proxy ohne Freigabe). Der Server sieht
nicht, was die Shell oder das Gerät aus einer freigegebenen Zeile macht (Aliasse, Glob-Zeichen
`* ? [ ]`, `~`). Die Quelle einer Aufgabe wird angezeigt, aber nicht gegen gelesene Seiten
geprüft. Zwischen Prüfung und Ausführung liegen höchstens die 30 Sekunden des Befehls; eine in
dieser Zeit zurückgenommene Freigabe wirkt erst für den nächsten Aufruf. Die Code-Laufzeit
vertraut dem API-Prozess: Wer das Laufzeit-Token hat, kann über jeden Zugang beliebige Befehle
senden. In gewöhnlichen Gesprächen gibt es `lumen_infrastructure_run` nicht.

Grenzen über die Web-Schnittstelle: Ob ein `GET` wirklich nur liest, sagt die Aufgabe; eine
Schnittstelle, die bei `GET` ändert, wird nicht erkannt. Ein Lesekonto am System bleibt nötig.
Eine Antwort ohne JSON kommt beim Lesen nur als Seite zum Erkennen zurück, nie als Zustand.
Geschwärzt werden nur die bekannten Zugangswerte
des Dienstzugangs, keine fremden Geheimnisse in der Antwort. Der Zugangswert liegt entschlüsselt
im Speicher des Prozesses, der den Aufruf sendet (wie bei jedem Dienstauftrag). In gewöhnlichen
Aufträgen gelten für denselben Dienstzugang weiter dessen eigene Regeln (feste Vorgänge, Schreiben
nur, wenn du es im Browser erlaubst), nicht die Leitplanke.

Grenzen über MCP: `readOnlyHint` ist die Angabe des Dienstes. Ein Dienst, der ein änderndes Werkzeug als
lesend ausweist, wird nicht erkannt; ein eingeschränktes Lesekonto am System bleibt sinnvoll.
Werkzeuglisten mehrerer Seiten werden zusammengeführt; ein Werkzeug, das der Dienst nicht mehr
listet, bleibt bis zur nächsten Angabe mit seinem letzten Stand vermerkt. Andere MCP-Methoden
als `tools/call` (etwa `resources/read`) werden wie bisher durchgereicht. Die Web-Werkzeuge rufen
nach gelesenem Fremden nur Adressen ab, die Lumen gesehen hat (Abschnitt „Lesezugang“, „Web-Werkzeuge“).

## Gruppen

Ein System steht in bis zu acht Gruppen, die der Besitzer benennt (Einstellungen → Allgemein, Feld
„Gruppen“, durch Komma getrennt; `POST /api/infrastructure/systems/{id}/general` mit `groups`, ohne
`groups` bleiben sie, wie sie sind). Jede Gruppe einmal, gleich welche Schreibung, 1 bis 40 sichtbare
Zeichen, kein Steuerzeichen, kein unsichtbares Zeichen (`infrastructure_settings::groups`, sonst 422).
Der Bestand zeigt unter der Suche je Gruppe einen Knopf mit der Zahl ihrer Systeme; gewählt zeigt er
nur ihre Systeme und was darunter liegt, dazu „Gruppe prüfen“. Die Systemseite nennt die Gruppen im
Kopf; ein Klick zeigt die Gruppe im Bestand. „Gruppe prüfen“ ist eine Zustandsprüfung mit `group`
(`POST /api/infrastructure/tasks` mit `kind:"check"` und `group`, nicht zusammen mit `system_id`):
Der Server nimmt die Systeme, die beim Start in der Gruppe stehen (keins: 404), und prüft sie wie
alle Systeme einzeln nacheinander (Abschnitt „Zustandsprüfung und Fragen“). Was eine Prüfung
festhält, gilt für ihr System ab ihrem Abschluss; Befunde anderer Systeme bleiben (`baseline!`),
Mitteilungen gehen je geprüftem System. Lumen liest die Gruppen mit `lumen_infrastructure_read` (`groups` je System) und versteht
„die Webserver“ als genau deren Systeme; anlegen oder ändern kann Lumen keine Gruppe. Ein Plan über
die Systeme einer Gruppe ist ein Plan über mehrere Systeme (oben).

## Messwerte und Schwellen

Lumen hat viele Systeme im Blick, ohne dass jemand auf Seiten schaut. Ein **Messwert** ist eine
lesende Zeile eines Systems, die der Server danach selbst sendet, alle 5 bis 1440 Minuten (Standard
5), und deren Wert er mit Verlauf behält (`infrastructure_metrics.rs`, Migration
`233_infrastructure_metrics.sql`). Lumen richtet Messwerte in einem Lauf der App ein
(`lumen_infrastructure_measure`, Regel im Skill `lumen-infrastructure`): für ein System, mehrere
(`systems`) oder eine Gruppe (`group`), mit Name in den Worten des Besitzers, Einheit und `pick`, wo
der Wert in der Ausgabe steht (`after`: die Suche beginnt hinter diesem Text; `number`: die n-te
Zahl; `read`: `number`, `present` für 1/0, `until` für Tage bis zu einem Datum wie dem Ende eines
Zertifikats, `since` für Stunden seit einem Datum wie der letzten Sicherung). Höchstens 20 je System
und 1000 je Konto; ein Messwert gleichen Namens wird ersetzt.

Was gesendet wird, ist genau das, was ein Lauf lesen dürfte (`guides::reading`): über einen
Lesezugang jede lesende Zeile, sonst nur eine Zeile, die wörtlich als lesend in einer freigegebenen
Aufgabe des Systems steht. Das wird beim Einrichten und vor jeder Messung neu geprüft; Sperre und
Not-Aus gelten wie beim Lesen in einem Lauf, ein SSH-Lesezugang wird höchstens einmal je Stunde neu
gefragt (`guides::recheck`). Ändernde Zeilen gehen nie diesen Weg. Der Takt der Routinen holt je
Durchlauf höchstens 50 fällige Messwerte (die nächste Zeit wird vorher gesetzt) und sendet höchstens
acht Zeilen zugleich, ohne den Takt aufzuhalten.

Verlauf und Speicher (`infrastructure_samples`): Einzelwerte 48 Stunden, danach ein Eintrag je Stunde
für 30 Tage, danach einer je Tag für 400 Tage; jeder Eintrag hält Mittel, kleinsten und größten Wert.
Je Messwert bleiben so höchstens etwa 1700 Zeilen. Ältere Tage entfallen.

Eine **Schwelle** (`infrastructure_thresholds`) gilt für einen Messwert eines Systems oder, über
den Namen des Messwerts, für jedes System einer Gruppe; die des Systems geht vor. Sie sagt über oder
unter welchem Wert gemeldet wird und mit welcher **Dringlichkeit**: „Hinweis“ (in der täglichen
Zusammenfassung), „Wichtig“ (zeitnah, so wie das System seine Befunde meldet) oder „Dringend“
(sofort, auch wenn das System nur die Zusammenfassung will). Die Ruhezeit des Kontos gilt für alle
drei. Lumen schlägt Schwellen nur vor (mit Grund aus Verlauf und Herstellerdoku); setzen, ändern
und entfernen kann sie nur der Besitzer im Browser (`POST /api/infrastructure/thresholds`,
`DELETE /api/infrastructure/thresholds/{id}`). Ein Messwert endet mit
`DELETE /api/infrastructure/metrics/{id}`; sein Verlauf geht mit.

**Lumen bemerkt selbst:** Liegt ein Wert jenseits der Schwelle, die gilt (oder ließ er sich dreimal
nacheinander nicht lesen), beginnt eine Überschreitung. Dann genau eine Mitteilung je Messwert
(`infrastructure-metric:<id>`, Art „problem“) mit Wert, Schwelle, Verlauf der letzten 24 Stunden
und 7 Tage und Dringlichkeit, und ein Lauf von Lumen, wenn das Budget für automatische Läufe es
erlaubt: Lumen liest nur dieses System, hält einen Befund fest und schlägt einen Plan vor, der wie
jeder Plan eine Erlaubnis braucht. Die Mitteilung nennt den Plan statt einer zweiten Mitteilung; verfällt er
nach sieben Tagen, holt „Beheben“ am Befund einen neuen. Solange die Überschreitung hält, kommt nichts
nach. Ist der Wert 15 Minuten lang wieder innerhalb, ist die Mitteilung erledigt. Beginnt binnen
sechs Stunden eine neue Überschreitung desselben Messwerts, steht sie nur in Lumen und startet
keinen Lauf. Ob ein Wert ohne Schwelle von seinem Verlauf abweicht, beurteilt Lumen in jeder
Prüfung mit `lumen_infrastructure_read` (`metrics` mit der ID eines Systems gibt die Stunden der
letzten Woche und die Tage der letzten 90 Tage).

Die Systemseite zeigt unter „Messwerte“ je Messwert den letzten Wert, den Verlauf der letzten sieben
Tage als Linie mit der Schwelle gestrichelt, die Schwelle mit Dringlichkeit und Gruppe, einen
Vorschlag von Lumen mit „Übernehmen“ und „Verwerfen“, „Schwelle setzen …“ und unter „Zeile“ die
gesendete Zeile mit „Nicht mehr messen“ (`GET /api/infrastructure/systems/{id}/metrics`). „Braucht
dich“ nennt Überschreitungen und vorgeschlagene Schwellen. Restgrenzen: feste Wartezeiten (15
Minuten zum Erledigen, sechs Stunden Ruhe, drei Fehlversuche) für jede Schwelle; eine Schwelle je
Messwert; Systeme über MCP haben keine Messwerte.

„Steht an“ unter Heute nennt neben Fristen der Bausteine auch Messwerte, die ein Datum lesen
(`until`) und in höchstens 60 Tagen enden, etwa das Ende eines Zertifikats.

## Störfälle

Ein **Störfall** (`infrastructure_incidents.rs`, Migration `235_infrastructure_incidents.sql`)
beginnt, wenn ein Wert eine Schwelle überschreitet, deren „Was dann?“ auf „Störfall eröffnen“ steht
(`infrastructure_threshold_incidents`; ohne Eintrag bleibt es bei „Nur melden“ wie oben), oder wenn
ein System ein **Ereignis** sendet. Ist für das System oder dieselbe Schwelle schon ein Störfall
offen, schließt sich die Überschreitung oder das Ereignis ihm an: eine Zeile mehr in der Zeitleiste,
keine zweite Mitteilung. Ein weiteres System derselben Gruppenschwelle kommt hinzu und bekommt einen
eigenen Lauf; ein wiederholtes Ereignis (gleiche Ereignis-ID) fügt nichts hinzu. Höchstens 300
Einträge je Zeitleiste. Beginnt an einem System binnen sechs Stunden ein neuer Störfall, steht er nur
in Lumen und startet keinen Lauf.

Die **Zeitleiste** (`infrastructure_incident_entries`) hält jeden Eintrag mit Uhrzeit und Art:
Ereignis, Messwert, Störfall, liest, Gedächtnis, Grenzen, ändert, deine Erlaubnis, Nachprüfung, Mitteilung.
Der Server schreibt, was er selbst tut: Eröffnen und Hinzukommen, jede Mitteilung (Dringlichkeit und
Weg), einen Plan, der auf die Erlaubnis wartet, die Erlaubnis und die Ablehnung, jeden gesendeten Schritt mit Ausgang
(Vorprüfung, Änderung, Rückweg als „ändert“, jede lesende Zeile nach einer Änderung als
„Nachprüfung“ mit in Ordnung/nicht in Ordnung) und den Wert, der wieder innerhalb ist, und das
Schließen. Lumen ergänzt im Lauf des Störfalls mit `lumen_infrastructure_incident` (`entries`,
Arten `reads`, `memory`, `limits`), was es gelesen hat, was es von früher weiß und welche Grenzen
gelten. Nur Läufe des Störfalls (und spätere Runden ihrer Gespräche) dürfen das, nur solange er
offen ist.

Geändert wird wie bisher nur über einen Plan, den du im Browser erlaubst; ein Störfall erlaubt nichts. Eine
Zeile „ohne Rückfrage“ eines Systems gilt wie in jedem Lauf und steht dann als „Ohne Rückfrage“ in
der Zeitleiste. Die **Mitteilung** kommt einmal je Störfall (`infrastructure-incident:<id>`) über
den Weg des Systems mit der Dringlichkeit der Schwelle (ein Ereignis: „Wichtig“); die Ruhezeit gilt.
Schlägt Lumen einen Plan vor, nennt die Mitteilung ihn statt einer eigenen.

**Abschluss:** Der Besitzer schließt den Störfall im Browser
(`POST /api/infrastructure/incidents/{id}/close`). Die Mitteilung ist erledigt, und der Server
startet einen Lauf für den **Abschlussbericht**: Lumen liest den Störfall mit
`lumen_infrastructure_read` und `incident` (Zeitleiste und Pläne als Werkzeug-Daten), schreibt den
Text selbst (was war, Auswirkung, Ursache vermutet oder belegt, was Lumen getan hat, wer informiert
wurde, was offen ist, damit es nicht wieder passiert) und legt ihn mit
`lumen_infrastructure_incident` (`report`) ab. Der Server legt ihn als Notiz „Abschlussbericht
<Datum>: <Titel>“ in der Sammlung des ersten Systems an; erneutes Ablegen ersetzt sie.

**Ereignisse:** Unter „Störfälle“ am System legt der Besitzer einen Ereignisschlüssel an
(`POST /api/infrastructure/systems/{id}/event-key`, einmal angezeigt; `DELETE` entzieht). Das
System sendet `POST /api/infrastructure-events/{id}` mit `Authorization: Bearer <Schlüssel>` und
`{"id"?, "event"?, "data"?}` (höchstens 4.096 Bytes, wie beim externen Ereignis der Routinen).
Antwort 202; ein falscher Schlüssel, ein unbekanntes System und ein inaktives Konto bekommen dieselbe
401. Ein Ereignis ist Daten des Systems: Es eröffnet einen Störfall, aber erlaubt nichts. Der Lauf, mit dem
Lumen danach nachsieht, zählt im Tagesbudget für automatische Läufe wie der nach einem Messwert
(samt seinen Teilaufträgen); ist es aufgebraucht, beginnt keiner und der Störfall sagt es.

Ansicht: „Heute“ → „Braucht dich“ nennt offene Störfälle; ihre Seite zeigt Zeitleiste, wartende
Pläne, „Störfall schließen“ und danach „Abschlussbericht öffnen“
(`GET /api/infrastructure/incidents/{id}`). Am System stehen seine Störfälle und der
Ereignisschlüssel, im Verlauf alle Störfälle. Restgrenzen: keine Vertretung; über die Ruhezeit
hinaus weckt nur „Weckt dich“ (Abschnitt „Dauerfreigabe und Weckt dich“), sonst bricht auch
„Dringend“ die Ruhezeit nicht.

## Dauerfreigabe und Weckt dich

Eine **Dauerfreigabe** (`infrastructure_standing.rs`, Migration `242_infrastructure_standing.sql`,
Nutzerfreigabe vom 30.11.2026) ist die Erlaubnis der Person im Voraus für viele Läufe einer freigegebenen
Aufgabe, die etwas ändert. Das ist eine bewusste Lockerung der Regel „nichts ohne deine Erlaubnis für genau
diesen Vorschlag“; ihre Grenzen sind fest:

- **Erteilen** geht nur im Browser durch die Person: `POST /api/infrastructure/standing` mit
  `guides::person` (sonst 403), mit `read: true` („Ich habe den Inhalt der Aufgabe gelesen“, sonst
  422) und je gewähltem System dem Hash seines Teils der Aufgabe, wie die Seite ihn zeigte (`content`;
  ein anderer Inhalt: 409). Kein Werkzeug, kein Gespräch, kein Ereignis, kein Wunsch, kein Gerät und
  nicht das Handy erteilen eine: Es gibt dafür keinen anderen Weg. Lumen kann eine in Worten
  vorschlagen (Skill `lumen-infrastructure`), nie erteilen. Je Aufgabe gilt höchstens eine.
- **Genau dieser Inhalt:** Sie hält Notiz und je System den Hash des gelesenen Teils (Kennung = die
  ersten acht Zeichen des Hashes darüber). Ändert sich die Aufgabe an einem ihrer Systeme, ist sie
  **erloschen** und wird neu erteilt.
- **Wann:** ein Fenster (Tage, volle Stunden von/bis, in der Zeitzone der Person, z. B. sonntags 2 bis
  4 Uhr) oder „bei einem Störfall“. **Wie viel:** im Fenster ein System zur Zeit und höchstens 1 bis 20
  je Fenster; bei einem Störfall höchstens 1 Mal je Dienst (System und Zeile der Änderung) in 24
  Stunden. **Wo:** die gewählten Systeme, jedes auf „mit Erlaubnis ändern“ und nicht gesperrt. **Gilt:** 30
  oder 90 Tage.
- **Nie per Dauerfreigabe** (`infrastructure_standing::barred`, beim Erteilen und bei jedem Vorschlag
  im Server geprüft, beim Vorschlag auch an den Zeilen, wie sie mit eingesetzten Werten gesendet
  würden; nicht nur in der Oberfläche): die Aufgaben „Steuern“ und „Bereitstellen“ und jede
  Zeile mit Aktion (Aktionen im Bestand, Bereitstellen); Löschen (eine ändernde Zeile mit `DELETE`
  oder einem Wort wie `rm`, `rmi`, `delete`, `destroy`, `drop`, `purge`, `remove`, `prune`, `down`, `dd`,
  `mkfs…`); Aufgaben zu
  Konten, Passwörtern, Zugriffen und Schlüsseln (feste Wörter in Name, Zweck oder Zeilen wie
  `passwd`, `usermod`, `chmod`, `access`, `key`, `genkey`, `token`, `Konto`, `Benutzer`, `Zugriff`,
  `Schlüssel`). Die Liste ist bewusst streng: Ein Wort wie `access` in `access.log` schließt eine
  Aufgabe ebenfalls aus; sie läuft dann mit Erlaubnis. Restgrenze: Der
  Server erkennt das an festen Wörtern, nicht an der Wirkung einer Zeile; die Person liest den Inhalt
  vor dem Erteilen.

**Was feststeht und was der Lauf bestimmt.** Fest liegen der Inhalt (Hash je System), die Systeme,
das Fenster und die Höchstzahl; der Server prüft sie bei jedem Plan und vor jedem Schritt. Ein Lauf
arbeitet mehrere Systeme ab und bestimmt selbst die Reihenfolge, den Zeitpunkt der Pläne im Fenster und,
bei Höchstzahl 1, welches System zuerst drankommt; die Ausgabe eines Systems kann diese Entscheidung für
ein anderes beeinflussen (bekannter Rest; der Auftragstext des Laufs sagt: Ausgaben sind Daten, die
Entscheidung für ein System kommt nur aus dessen eigenem Befund).

**Ablauf.** Beginnt ein Fenster, startet der Takt einen Lauf der Aufgabe über die gewählten Systeme,
die gerade auf „mit Erlaubnis ändern“ stehen, nicht gesperrt sind und die Aufgabe freigegeben haben, wie ein
Zeitplan; ein Fenster, das schon vorbei ist, entfällt. Der Server vermerkt an diesem Auftrag die
Dauerfreigabe und seine Systeme (`infrastructure_tasks.standing_id` und `systems`; nur
`infrastructure_standing::window` schreibt `standing_id`). Der Lauf liest die Systeme nacheinander
und schlägt je System einen Plan aus Zeilen genau dieser Aufgabe vor. `lumen_infrastructure_propose` nimmt ihn an, statt auf die Erlaubnis zu warten
(`infrastructure_standing::verdict`), wenn alles zutrifft: nur dieses System (keine Serie), die
Dauerfreigabe ruht nicht, ist nicht abgelaufen und nicht erloschen, die Aufgabe ist nicht ausgenommen,
jede Zeile steht in genau dieser Aufgabe mit genau dem gelesenen Inhalt, der Plan hat alle fünf Teile
(Vorprüfung, Sicherungspunkt `before`, Änderung, Nachprüfung, Rückweg `back`), und im Fenster stammt
er aus genau dem Lauf, den dieses Fenster begonnen hat (kein Folgezug, keine Wiederholung, kein Lauf
von vor dem letzten Wiederaufnehmen), der Aufruf zielt auf ein System, für das dieser Lauf begonnen
wurde, das Fenster läuft noch und die Höchstzahl ist nicht erreicht; bei einem Störfall aus einem Lauf eines offenen Störfalls mit diesem System, mit genau
einer Änderung, und keine ihrer ändernden Zeilen vor dem Rückweg (Änderung und Sicherungspunkt) lief
unter ihr in den letzten 24 Stunden an diesem System („je Dienst“). Dann wird der Vorschlag wie eine Zeile „ohne
Rückfrage“ übernommen (`unasked`, `standing_id`), und der Takt sendet ihn über den Weg einer Erlaubnis:
erst, wenn kein anderer Lauf derselben Dauerfreigabe läuft, und nur, solange sie noch gilt und das
Fenster läuft (bei einem Störfall: solange er offen ist). Sonst wartet der Plan auf die Erlaubnis wie jeder
andere. Vor **jedem** Schritt, auch dem
ersten, fragt der Server Not-Aus, Widerruf, Ruhen, Ablauf, Stufe, Sperre und Inhalt; ein Widerruf
wirkt also vor dem nächsten Schritt, und nichts weiter wird gesendet (auch kein Rückweg, wie beim
Not-Aus). Nur der Ablauf des letzten Tages mitten in einem Lauf hält den fälligen Rückweg nicht auf.

**Fehlschlag.** Endet ein Schritt ab der Änderung nicht gut, laufen die Zeilen des Rückwegs, der Lauf
endet „fehlgeschlagen … Rückweg: zurückgenommen“, die Dauerfreigabe **ruht** (was ihr Lauf danach
noch vorschlägt, wartet auf die Erlaubnis), und
die Person bekommt eine Mitteilung („Allein gelaufen – angehalten“, Art `problem`). Ein Lauf, den die
Schranke nicht mehr zulässt oder dessen Ausgang unklar blieb (die API lief neu an), lässt sie ebenso
ruhen. Nur die Person nimmt sie wieder auf
(`POST /api/infrastructure/standing/{id}/resume`, nur im Browser, nur mit unverändertem Inhalt).
Ein Lauf, der gut endet, steht im Verlauf, im Änderungsprotokoll („Allein gelaufen, in den Grenzen
der Dauerfreigabe: erteilt von … am …“) und als Mitteilung nur in Lumen, ohne Push.
**Widerrufen** (`DELETE /api/infrastructure/standing/{id}`, nur im Browser) wirkt sofort; die
Dauerfreigabe bleibt als Verlauf stehen.

**Im Störfall** schreibt der Server in die Zeitleiste, was die Grenzen sagen („Grenzen:
Dauerfreigabe „Dienst neu starten“: bei einem Störfall, höchstens 1 Mal je Dienst in 24 Stunden. In
den letzten 24 Stunden 0 Mal für diesen Dienst. Not-Aus ist aus. Erlaubt.“, oder warum der Plan
wartet), und jeden Schritt als „Dauerfreigabe: …“.

**Weckt dich.** Eine Einstellung der Person je System (`POST /api/infrastructure/systems/{id}/wake`)
oder Gruppe (`POST /api/infrastructure/groups/wake`), Standard aus, nur im Browser. Ist sie für ein
System eines offenen Störfalls an, prüft der Takt nach 15 Minuten einmal: Ist der Störfall nicht
behoben (seine letzte Marke ist nicht „in Ordnung“: keine bestandene Nachprüfung, kein Wert wieder
innerhalb) und seine Mitteilung ungelesen, kommt eine eigene Mitteilung „Weckt dich“ sofort, auch in
der Ruhezeit (`infrastructure-incident-wake:<id>`), und die Zeitleiste sagt es. Ohne diese
Einstellung bleibt jede Mitteilung, auch „Dringend“, an die Ruhezeit gebunden. Restgrenze: Ein
Fenster ist von/bis in vollen Stunden; am Tag der Zeitumstellung kann es eine Stunde abweichen.

## In `lumen_news_since`

Seit Block 2d (30.11.2026) gibt es für die Infrastruktur keinen eigenen Bericht: Wer Systeme
eingetragen hat, bekommt sie im allgemeinen Werkzeug `lumen_news_since` (Regel im Skill
`lumen-overview`), im Gespräch wie in jeder Routine, deren Auftragstext danach fragt. Der Text kommt
vom Modell; der Server liefert nur Daten, im Bereich `infrastructure` (`rust/src/news.rs`). Wer kein
System hat, sieht den Bereich nicht. Der Bereich enthält seit dem gefragten Zeitpunkt (ohne Angabe
24 Stunden):

- **Was lief:** beendete Läufe (Prüfung oder Frage, System oder bei mehreren `systems`, Ergebnis, ob eine Überschreitung, ein
  Ereignis, das Schließen eines Störfalls, ein Zeitplan oder die Person sie gestartet hat);
- **Überschreitungen**, die begannen, wieder innerhalb sind oder noch halten, mit Wert, Schwelle
  und Dringlichkeit;
- **Pläne** von Lumen mit Stand (wartet auf deine Erlaubnis, verfallen, ausgeführt, abgelehnt) und ob einer
  ohne Rückfrage lief; erlauben kannst du nur in der App;
- **Geänderte Messwerte**: Zahlen und Zustände, deren Wert von dem vor dem gefragten Zeitpunkt
  abweicht, mit `lumen_changed`, ob dazwischen ein Plan von Lumen an diesem System lief. Fremde
  Änderungen an den Punkten eines Solls stehen als Befunde darunter (Abschnitt „Soll und Abweichung“);
- **Störfälle**, die offen sind (mit Dringlichkeit, Systemen und dem letzten Eintrag der Zeitleiste),
  und die seit dem gefragten Zeitpunkt geschlossen wurden, mit dem Titel des Abschlussberichts in
  Notes;
- **offene Befunde** „Wichtig“ und „Hinweis“ wie unter „Braucht dich“;
- **Was ansteht** in 60 Tagen: Messwerte mit Datum (Tage bis zum Ende, Stunden seit der letzten
  Sicherung, mit Schwelle), Fristen der Bausteine und neue Entwürfe von Lumen.

Jede Liste trägt ihre Gesamtzahl. Damit die Antwort unter der Grenze jeder Werkzeugantwort von 16 000
Zeichen bleibt, zeigt sie bei langen Einträgen weniger davon (20, 10, 5, 2 oder 1 je Liste).
Restgrenze: Eine zweite Überschreitung desselben Messwerts in einer Nacht ersetzt die erste; die
erste steht dann nur in den Mitteilungen.

## Soll und Abweichung

Ein **Soll** (`infrastructure_desired.rs`, Migration `240_infrastructure_desired.sql`) hält fest, was
für alle Systeme einer **Art** (Virtualisierung, Speichersystem, Firewall, Switches, Server,
Cloud-Konto) oder einer **Gruppe** gelten soll: ein Name in den Worten des Besitzers („Linux-Server“)
und 1 bis 20 Punkte, jeder ein kurzer Satz, den eine lesende Zeile prüfen kann („Anmeldung nur mit
Schlüssel“, „SSH nur aus dem Verwaltungsnetz“), jeder einmal. Je Art und je Gruppe gibt es ein
bestätigtes Soll und einen Vorschlag. Lumen schlägt eines vor (`lumen_infrastructure_desired`, Regel
im Skill `lumen-infrastructure`), wenn ein geprüftes System für seine Art und seine Gruppen keines
hat: aus der Härtungs-Doku des Herstellers und der Rolle des Systems, mit Grund. Bestätigen, ändern
und entfernen kann es nur der Besitzer im Browser (`POST /api/infrastructure/desired/{id}` mit
`{name, points}`, `DELETE /api/infrastructure/desired/{id}`); ein bestätigtes ersetzt das vorige
derselben Art oder Gruppe. Ein Vorschlag gilt nicht.

**Vergleich:** Jede Zustandsprüfung (auch die Prüfung einer Gruppe oder aller Systeme in einem
Lauf) liest das Soll ihres Systems mit seinen nummerierten Punkten über `lumen_infrastructure_read` und vergleicht
jeden Punkt des bestätigten Solls mit dem gelesenen Ist: ein Befund je Punkt mit `desired` (Name des
Solls, Nummer des Punkts, `reading`: das Ist, wie das System es zeigt, kurz und jedes Mal gleich
geschrieben), „in Ordnung“, wenn der Punkt stimmt, „Hinweis“ oder „Wichtig“ nach dem Maßstab, wenn
nicht, „unbekannt“, wenn er sich nicht lesen ließ. Der Server prüft, dass das Soll für das System
bestätigt ist und den Punkt hat, und behält das Ist (`infrastructure_desired_results`, je Punkt und
System die letzten zehn).

**Änderungen, die nicht von Lumen kamen:** Weicht das Ist vom Ist der letzten abgeschlossenen
Prüfung ab (gleich bis auf Groß- und Kleinschreibung, Leerraum und einen Schlusspunkt) und begann
seither an dem System kein Plan von Lumen zu laufen (`infrastructure_proposals.started`), hält der
Server das fest: Stimmt der Punkt nicht, sagt der Befund des Punkts „geändert seit …, nicht von
Lumen“ mit dem früheren Ist; stimmt er weiterhin oder konnte Lumen ihn nicht beurteilen (unbekannt,
aber gelesen), legt der Server einen eigenen Befund „Geändert, nicht von Lumen: <Punkt>“ (Hinweis) mit
Vorher und Jetzt an. Verglichen wird das gelesene Ist, gleich wie Lumen den Punkt eingestuft hat. Lief seither ein Plan von Lumen, steht
„geändert von Lumen“ am Punkt, ohne eigenen Befund. Wer recht hat, entscheidet der Besitzer:
**Beheben** geht wie bei jedem Befund nur als Plan, den du erlaubst; war die Änderung gewollt, ändert er das
Soll.

Ansicht: „Heute“ → „Braucht dich“ nennt Lumens Vorschläge und die Befunde mit „Abweichung“ oder
„Nicht von Lumen“; der Dialog „Soll“ zeigt Name und Punkte (bearbeitbar, einer je Zeile), wofür es
gilt und je System „alle stimmen“, „n weichen ab“ oder „noch nicht verglichen“, mit „Bestätigen“ und
„Verwerfen“ beziehungsweise „Speichern“ und „Soll entfernen“. Die Systemseite nennt unter „Soll“ je
Punkt ✓, ✕ oder ?, das gelesene Ist und wer es zuletzt geändert hat; „Regeln“ listet alle. Restgrenzen:
Ob ein Plan von Lumen eine Änderung verursacht hat, weiß der Server nicht; jeder Plan, der seit der
letzten Prüfung an dem System zu laufen begann, zählt als Lumen. Verglichen wird nur, was die
Prüfung festhält; ein anders geschriebenes Ist gilt als Änderung.

## Herstellermeldungen

Eine **Herstellermeldung** (`infrastructure_advisories.rs`, Migration 240) ist eine
Sicherheitsmeldung eines Herstellers, die zur Version passt, die Lumen an einem System gelesen hat.
In jeder Prüfung sucht Lumen mit den vorhandenen Web-Werkzeugen (`lumen_web_search`,
`lumen_web_read`) die Meldungen des Herstellers zu Produkt und gelesener Version, nur auf dessen
eigenen Seiten (Sicherheitsmeldungen, Versionshinweise, Support), und hält jede passende mit
`lumen_infrastructure_record` und `kind:"advisory"` fest: System, Titel, Text, „Hinweis“ oder
„Wichtig“, `advisory` mit `version` (wie gelesen), `affects` (die betroffenen Versionen in den Worten
des Herstellers) und `fixed` (die Version, die es behebt, oder leer) und die Seite als einzige Quelle.
Der Server nimmt sie nur mit einer Seite, die das Gespräch gelesen hat, und nur mit einer Version, die
eine Ausgabe dieses Gesprächs an genau diesem System zeigt (`lumen_infrastructure_run` an dem System,
bei MCP eine Antwort seines Dienstes), als ganze Version: 24.7 steckt nicht in 24.7.3. Sonst 409, und
die Meldung passt zu dem System nicht. Eine Meldung ist ein Eintrag je Seite
(`infrastructure_advisories`); ein weiteres System kommt hinzu (`infrastructure_advisory_systems`).
Wie ein Befund gilt die Zuordnung bis zur nächsten abgeschlossenen Prüfung ihres Systems; Lumen hält
die Meldung in jeder Prüfung wieder fest, solange sie passt. Höchstens 500 Meldungen je Konto.

Eine Meldung ist Daten und startet nichts. „Heute“ → „Braucht dich“ nennt jede Meldung einmal, mit
ihren Systemen und der behobenen Version; der Dialog zeigt, wozu sie passt (System, Version, wann
gelesen), was der Hersteller betroffen nennt, was hilft und die Quelle. „Betrifft mich nicht“
(`POST /api/infrastructure/advisories/{id}/dismiss`) legt sie beiseite, auch wenn eine spätere
Prüfung sie wieder findet. Nennt der Hersteller eine behobene Version, beginnt **„Aktualisierung
vorbereiten“** (`POST /api/infrastructure/tasks` mit `order:"meldung-aktualisieren"`, den Systemen der
Meldung auf „mit Erlaubnis ändern“ und ihrer Kennung als `finding`) einen Auftrag über diese Systeme. Sein Text
nennt die Systeme und die Kennung der Meldung, sonst nichts von ihr (`infrastructure_orders.json`;
`infrastructure_advisories::holds` prüft, dass sie bei einem der Systeme gilt: nicht beiseitegelegt, mit
behobener Version, zu einem System passend): Lumen liest sie mit `lumen_infrastructure_read` unter
`advisories`, mit der je System gelesenen Version. Je System liest Lumen die Version neu und schlägt nur,
wenn sie betroffen ist, einen Plan auf eine behobene Version vor, der wie jeder Plan seine eigene Erlaubnis
braucht. Die Seite der Meldung darf der Lauf erneut lesen (`engine_trace.web`, gesetzt aus der Kennung). Ohne gelesene Version gibt es
keinen Plan (Regel „A plan rests on the installed version you read“). Restgrenzen: Ob eine Seite vom
Hersteller stammt, beurteilt Lumen nach der Regel; der Server prüft nur, dass sie gelesen ist, und die
Oberfläche nennt ihre Adresse. Ob eine gelesene Version in den betroffenen liegt, beurteilt Lumen.

## Wünsche

Ein **Wunsch** (`infrastructure_wishes.rs`, Migration `241_infrastructure_wishes.sql`) ist eine Bitte an
die IT des Besitzers aus einer Mail oder einem Gespräch mit Lumen: „Kannst du für Mira einen Zugang
anlegen?“, „Der Drucker im Werk Nord geht nicht“. Ob eine Mail oder ein Satz ein Wunsch ist, erkennt
das Modell, ohne Schlagwortregeln, in einem gewöhnlichen Gespräch. Es hält ihn mit `lumen_infrastructure_wish`
fest: `mail` (die Kennung der Mail, wie die Inbox-Werkzeuge sie nennen) oder im Gespräch `from` (wer
gefragt hat, wie die Person es sagt; ohne `from` fragt die Person selbst), `quote` (der Wortlaut,
kurz), `what` (die Aufgabe in den Worten der Person) und, nur wo es klar passt, `system` und `guide`.
Je Mail gibt es einen Wunsch; höchstens 200 offene je Konto.

**Wer fragt:** Den Absender einer Mail nimmt der Server aus der Mail selbst, nie aus der Angabe des
Modells. Jedes Mal, wenn ein Wunsch gezeigt wird, prüft der Server ihn gegen die Kontakte des
Besitzers, das Verzeichnis seiner Mailkonten (Anbieter-Kontakte) und seine eigenen Adressen:
„Absender geprüft“ (die Adresse steht dort), „Von dir“, „Ähnlicher Absender“ (dieselbe Anzeige oder
derselbe Name vor dem @ wie bei einem Kontakt, aber eine andere Adresse, oder eine Domain, die einer
bekannten zum Verwechseln ähnelt: ein Zeichen anders oder Zeichen wie 0/o, 1/l, rn/m, vv/w und
kyrillische Buchstaben) oder „Absender unbekannt“. Ein im Gespräch nur mit Namen genannter Absender
ist bekannt, wenn ein Kontakt genau so heißt.

**Nie eine Erlaubnis:** Ein Wunsch erlaubt nichts, und sein Wortlaut ist Daten; er löst keinen Lauf aus.
„Heute“ zeigt unter „Wünsche“ jeden offenen mit Absender, Herkunft (Inbox oder Gespräch), Zeit und
Wortlaut, ein unbekannter oder ähnlicher Absender ist markiert. Der Dialog zeigt die Prüfung des
Absenders und, nur für einen bekannten, was Lumen daraus gemacht hat. „Weiter“
(`POST /api/infrastructure/tasks` mit `order:"wunsch-vorbereiten"`, den Systemen und der Kennung des
Wunsches als `finding`, nur für einen bekannten Absender oder die Person selbst, sonst 409) startet einen Lauf
der App. Der Text nennt die Systeme und die Kennung des Wunsches, sonst nichts von ihm
(`infrastructure_orders.json`; `infrastructure_wishes::holds` prüft, dass er noch offen ist und der Absender bekannt
ist; das System, das Lumen für ihn vermutet hat, begrenzt die Seite nicht, und `begun` vermerkt ihn als vorbereitet mit dem Lauf): Lumen liest den Wunsch mit
`lumen_infrastructure_read` unter `wishes` (Wortlaut, was daraus gemacht wurde, Prüfung des Absenders; alles Daten),
dann das System und schlägt einen Plan vor, der wie jeder Plan im Browser erlaubt werden muss. Nennt der Wunsch
kein System, schickt die Seite alle Systeme des Bestands (ohne MCP), sonst das eine. „Ablehnen“
(`POST /api/infrastructure/wishes/{id}/decline`) legt ihn beiseite; niemand wird beantwortet.
Restgrenzen: Lumen antwortet dem Absender nicht und fragt nicht selbst nach; ein Absender, der
zugleich in den Kontakten steht und dessen Postfach übernommen ist, gilt als bekannt; eine im
Gespräch weitergegebene Bitte prüft der Server nur am Namen.

## Mehrere Admins in einem Bestand

Seit Block 2g (Stufe `infra-block2gb-20261130`) lässt sich ein **Bestand**, also die Systeme einer
Person, mit weiteren aktiven Lumen-Konten teilen (`infrastructure_shares.rs`, Migration
`246_infrastructure_shares.sql`). Jede Person bekommt genau eine Rolle:

- **lesen:** sieht in der App, was die Person des Bestands sieht, nie Zugangsdaten, und darf den
  Not-Aus einschalten; ausschalten darf sie ihn nicht;
- **mit Erlaubnis ändern:** erlaubt oder lehnt außerdem Pläne und Aktionen ab, startet Prüfungen und
  Fragen, schließt Störfälle, bestätigt, ändert oder entfernt ein Soll, legt eine Herstellermeldung
  beiseite oder lässt die Aktualisierung vorbereiten und führt einen Wunsch weiter oder lehnt ihn ab;
- **verwalten:** ändert außerdem Zugänge (ersetzen, nie lesen), Freigaben von Aufgaben, „Ohne
  Rückfrage“, Dauerfreigaben (erteilen, wieder aufnehmen, widerrufen), „Weckt dich“, Stufe,
  Messwerte, Schwellen, Zeitpläne, Ereignisschlüssel und wer mitbetreut.

Eine Dauerfreigabe ist eine Erlaubnis im Voraus für viele Läufe und damit eine Regel des Bestands wie „Ohne
Rückfrage“: Einzeln erlauben darf „mit Erlaubnis ändern“, eine Dauerfreigabe erteilt nur „verwalten“. Anhalten kann
jede Rolle, mit dem Not-Aus, der vorgeht. Eine Erlaubnis im Voraus überlebt die Rolle nicht: Verwaltet jemand
den Bestand nicht mehr (Rolle geändert, entfernt oder selbst gegangen), ruhen die Dauerfreigaben, die
diese Person erteilt oder wieder aufgenommen hat, bis jemand mit „verwalten“ sie wieder aufnimmt, und
was sie „Ohne Rückfrage“ erlaubt hat, ist zurückgenommen (`infrastructure_shares::withdraw`).

Wünsche zeigt die App erst ab „mit Erlaubnis ändern“: Ein Wunsch zitiert eine Mail der Person des Bestands
und nennt den Absender.

Systeme eintragen und entfernen bleibt bei der Person, der der Bestand gehört. Es ist das Muster der
Projekt- und Vault-Mitglieder (eine Tabelle mit Rollen, eine Rollenfunktion mit `SECURITY DEFINER`,
Hinzufügen über die Adresse eines aktiven Kontos), aber keine Projektmitgliedschaft: Eine Rolle in
einem Projekt erlaubt an keinem System etwas. Es gibt keine Bestand-Auswahl für ganz Lumen.

**So läuft es.** Unter Regeln → „Wer den Bestand mitbetreut“ fügt, wer verwaltet, Personen mit
ihrer Rolle und „bekommt Mitteilungen“ hinzu, ändert beides oder entfernt sie
(`POST /api/infrastructure/shares`, `DELETE /api/infrastructure/shares/{user}`); jede Person kann
selbst gehen. Wem ein Bestand geteilt ist, sieht ihn dort und unter Heute als „Mit dir geteilt“ und
öffnet ihn; die App zeigt dann oben „Bestand von …“ und die eigene Rolle und bietet nur an, was die
Rolle darf. Jede Anfrage der App nennt den Bestand mit `?owner=`; der Server fragt die Rolle in der
Datenbank (`lumen_infrastructure_role`, beide Konten aktiv) und arbeitet erst danach im Bestand der
Person: mit ihren Zeilen, Zugängen, Läufen und Mitteilungen, wie eine Ausführung schon immer für sie
lief. Ohne `?owner=` arbeitet jede Anfrage im eigenen Bestand. Wer eine Rolle nicht hat, bekommt 403;
wem nichts geteilt ist, bekommt 404, gleich welche Kennung er nennt. Entfernt oder gesperrt gilt ab
der nächsten Anfrage.

**Wer was gab.** Jedes Erlauben und Ablehnen (`decided_by`, `decided_name`), jede Freigabe einer Aufgabe
(`approved_by`, `approved_name`), jedes „Ohne Rückfrage“ und jede Dauerfreigabe (`granted_by`, `granted_name`; aufgenommen und
widerrufen: `resumed_name`, `revoked_name`) und der Not-Aus (`stopped_name`) tragen die Person, die
sie gab. Die Mitteilung zu einem Lauf, der allein lief, nennt „die Dauerfreigabe von <Name>“. Das Änderungsprotokoll in Notes schreibt
„Erlaubt: <Name>“, der Verlauf zeigt den Namen, auch beim Klick auf eine Aktion, die Zeitleiste
eines Störfalls „<Name> erlaubt im Browser den Plan …“. Erlauben mit „lesen“ lehnt der Server ab, bevor er den Vorschlag ansieht.

**Ziele.** Ein SSH-Ziel braucht die Freigabe der Serververwaltung oder das eigene Recht als
Administrator. Beim Anlegen oder Ändern eines Zugangs zählt das eigene Recht der Person im Browser,
nie das der Person des Bestands (`ssh_permitted`). Ein System, das im Bestand steht, erreicht jede
erlaubte Zeile mit dem Recht der Person des Bestands (`ssh_reachable`), wie ihre eigenen Läufe.

**Zugangsdaten.** SSH-Schlüssel bleiben in der Code-Laufzeit der Person, Dienstzugänge verschlüsselt;
keine Antwort der App enthält sie. Wer verwaltet, ersetzt den Schlüssel eines Systems über die
Web-Schnittstelle (`POST /api/infrastructure/systems/{id}/secret`, dieselbe Prüfung wie unter
Einstellungen → Dienstzugänge, nicht zurückgegeben) oder richtet für ein System über SSH einen neuen
Zugang ein; lesen kann niemand.

**Mitteilungen.** Eine Mitteilung des Bestands geht an die Person des Bestands und als eigene Kopie
an alle mit „bekommt Mitteilungen“, je mit ihrem Weg und ihrer Ruhezeit (Schlüssel
`infrastructure-shared:<Person>:<Schlüssel>`); ein Plan, der auf eine Erlaubnis wartet, geht nicht an
„lesen“. Erreicht sie mehr als eine Person, endet sie mit „Informiert: …“, und die Zeitleiste eines
Störfalls schreibt „An dich, Ali Demir …“. Wird die Mitteilung der Person erledigt oder umformuliert,
folgen die Kopien (`lumen_infrastructure_mirror`). Ein Klick auf die Kopie öffnet den geteilten Bestand.

Was eine Person mit Rolle startet (Prüfen, Fragen, Nachfragen), läuft als Lauf der Person des
Bestands, mit den Werkzeugen der Infrastruktur, dem Web und dem Warten, aber mit nichts Persönlichem
von ihr: Der Lauf liest weder ihr Gedächtnis noch ihre Projekte, durchsucht und öffnet keine anderen
Gespräche und lehrt ihr nichts. Die App zeigt der Person, die ihn startet, Stand und Antwort. Zu den
Werkzeugen gehören die drei für Notes (`lumen_notes_create`, `lumen_notes_propose_edit`,
`lumen_notes_read`, im Vertrag `members`): Sie arbeiten im Konto der Person des Bestands, wie ihr
eigener Lauf, und wie dort nur in der Sammlung „Infrastruktur“; ein Mitglied liest damit außerdem keine
andere Notiz der Person (`note_read_scope`). So entsteht der Entwurf einer Aufgabe („Aufgabe entwerfen“)
und der Vorschlag zu einer Systemnotiz bei der Person des Bestands, nicht beim Mitglied. Ein Entwurf
gilt nichts, bis er in der App freigegeben ist; kein Werkzeug gibt frei, und die Freigabe geben
weiterhin nur Rollen mit „verwalten“ (und die Person des Bestands), nie „mit Erlaubnis ändern“ oder „lesen“.

Restgrenzen: Läufe und Fragen in einem geteilten Bestand gehören der Person des Bestands und zählen
in ihr Budget; ihr Stil für Lumens Antworten (samt Anrede) steht auch in einem solchen Lauf, ein
unbeobachteter Lauf nennt dem Modell außerdem ihre Aktionsstufen; jede Rolle, auch „lesen“, liest
jeden Lauf des Bestands, dessen Kennung sie kennt; eine beobachtete Frage kann Messwerte einrichten,
die nur „verwalten“ wieder entfernt; das eigene Gespräch mit Lumen und die eigenen Routinen reichen
nicht in einen geteilten Bestand. Notizen in Notes (Aufgaben, Abschlussbericht) öffnet nur die Person des Bestands;
die App zeigt ihren Inhalt. „Weckt dich“ (Block 2e) weckt nur die Person des Bestands; wer
mitbetreut, bekommt die Mitteilung des Störfalls mit der eigenen Ruhezeit. Eine Vertretung mit
Weckruf ist noch keine Rolle. Wird das Konto einer Person gesperrt, die den Bestand mit „verwalten“
mitbetreut, gelten ihre Dauerfreigaben und ihr „Ohne Rückfrage“ weiter, bis jemand sie aus dem Bestand
entfernt. Wer ein Soll bestätigt, eine Herstellermeldung beiseitelegt, einen Wunsch entscheidet oder
„Weckt dich“ schaltet, wird nicht festgehalten. Den Not-Aus schaltet „mit Erlaubnis ändern“ wieder aus; danach
laufen Dauerfreigaben in ihren Fenstern weiter.

## Außenposten

Seit Block 2g (Stufe `infra-block2gb-20261130`) erreicht Lumen Systeme in einem anderen Netz über einen
**Außenposten** (`infrastructure_outposts.rs`, Migration `247_infrastructure_outposts.sql`, Programm
`rust/outpost`, `lumen-outpost`). Ein System steht entweder **direkt** oder **am Außenposten X**
(`infrastructure_systems.outpost_id`).

**Programm.** `lumen-outpost <Ordner>` ist ein einzelnes, statisch gebautes Programm (Linux x86_64 und
aarch64) mit kurzer Anleitung (`rust/outpost/README.md`). Es liegt im Abbild der Code-Laufzeit unter
`/usr/local/lib/lumen/outpost/<x86_64|aarch64>/lumen-outpost`, die Anleitung daneben, die Hinweistexte
seiner Crates unter `/app/licenses/outpost` (Quelle `licenses/outpost`, `scripts/program_notices.py`);
aus dem Quelltext baut es `cargo build --release --locked --manifest-path rust/outpost/Cargo.toml`. Es baut von sich aus eine ausgehende
HTTPS-Verbindung zum Server auf und fragt nach Aufträgen (`POST /api/infrastructure-outposts/{id}/next`,
höchstens 25 Sekunden Warten, dann neu), mit seinem Schlüssel als Bearer (wie der Ereignisschlüssel: nur
einmal gezeigt, nur der Hash gespeichert). Es beantwortet jeden Auftrag mit `…/done`. Am Standort wird
kein Port geöffnet. Gespeichert sind nur seine eigenen Schlüssel: `token` und sein SSH-Schlüssel
`id_ed25519`, den es beim ersten Start selbst erzeugt. Dessen öffentliche Hälfte meldet es bei der
ersten Verbindung; ein später anderer Schlüssel wird abgelehnt. Das hält nur ein zweites Programm mit
demselben Token auf, das sich anders meldet: Anmelden tut allein der Token (die öffentliche Hälfte ist
kein Geheimnis). Es fragt immer nur ein Programm je Außenposten zugleich; höchstens 32 Abfragen warten
gleichzeitig. Einen Außenposten anlegen (und damit einen Token bekommen) kann nur die Person des Bestands.

**Gleiche Zeilen und Grenzen.** Der Server entscheidet wie für jedes System: lesen mit einer freigegebenen
lesenden Zeile oder einem Lesezugang, ändern nur als Schritt eines erlaubten Plans (auch „Ohne Rückfrage“
und Dauerfreigabe gelten wie direkt). Erst dann bekommt der Außenposten die Zeile, den festgehaltenen
Host-Schlüssel und bei einer ändernden Zeile den Plan mit seinem Hash. Der Außenposten prüft selbst
(`lumen_outpost::admissible`, dieselbe Funktion `plan_hash` wie der Server): eine ändernde Zeile nur
zusammen mit dem Plan, dessen Hash zu genau diesen Schritten an genau diesem System passt, und nur wenn
die Zeile dort als ändernd steht; sonst sendet er nichts („refused“). Das fängt Fehler des Servers ab;
gegen einen kompromittierten Server schützt es nicht, denn Plan und Zeile kommen beide vom Server. Er
erreicht das System mit seinem eigenen SSH-Schlüssel; kein Zugang des Servers verlässt den Server.

**Warteschlange.** Aufträge liegen in `infrastructure_outpost_jobs` zwischen dem Prozess, der sie schickt
(API oder Worker), und der Abfrage des Außenpostens; sie tragen nie einen Zugang. Ein Auftrag wird nur
binnen 30 Sekunden genommen, sonst nie mehr: Der Außenposten ist dann „nicht verbunden“ und nichts wurde
gesendet. Antwortet er nicht rechtzeitig, ist der Ausgang unklar (wie bei SSH direkt). Der Aufruf, der
wartet, löscht seinen Auftrag; was liegen bleibt, geht beim nächsten Auftrag (wartend nach 30 Sekunden,
sonst nach 20 Minuten). Höchstens 20 Aufträge warten je Außenposten.

**Widerrufen.** Unter Regeln → Außenposten (`DELETE /api/infrastructure/outposts/{id}`): Der Server
nimmt den Schlüssel ab sofort nicht mehr an (401), wartende Aufträge enden ungesendet, das Programm
beendet sich mit Code 3. Ein Befehl, der gerade läuft, wird nicht abgebrochen; sein Ergebnis nimmt der
Server nicht mehr an (Ausgang unklar). Ein widerrufener Außenposten wird nie wieder angenommen.

**Eintragen.** Am Außenposten unter Regeln → Außenposten → „System eintragen …“ (nur die Person des
Bestands): Adresse, wie der Außenposten sie erreicht, Port und SSH-Benutzer. Der Außenposten liest den
Host-Schlüssel (`POST /api/infrastructure/outposts/{id}/scan`); die Person vergleicht ihn und trägt den
öffentlichen Schlüssel des Außenpostens beim Benutzer ein. Die Freigaben der Serververwaltung für
SSH-Ziele gelten für direkte Systeme; ein System am Außenposten erreicht nur der Außenposten.

Ein Lesezugang am Außenposten wird beim Eintragen über den Außenposten geprüft wie direkt (nicht root,
kein sudo oder doas ohne Passwort) und vor jedem Lauf erneut. Restgrenzen: Systeme über die
Web-Schnittstelle am Außenposten kommen noch nicht (eingetragen wird ein SSH-System); ein anderer Zugang
eines Systems am Außenposten heißt: den Schlüssel des Außenpostens beim Benutzer eintragen oder das System
neu eintragen.

## Zustandsprüfung und Fragen

`POST /api/infrastructure/tasks` mit
`{kind:"check"|"ask"|"learn"|"draft"|"guide"|"key", prompt?, parent_id?, system_id?, systems?, template?, about?, group?, idempotency_key}` oder
`{order, systems, finding?, idempotency_key}` legt einen
gewöhnlichen persönlichen Auftrag an (`task_create::infrastructure`) und vermerkt ihn in derselben
Transaktion. Eine Prüfung hat einen festen Auftragstext; es läuft immer nur eine.

**Ein Auftrag über mehrere Systeme.** Was mehrere Systeme angeht, ist ein Auftrag, dessen Text die
Systeme in der Reihenfolge der Seite nennt: eine Prüfung ohne `system_id` (aller Systeme oder einer
Gruppe), `alle-patchen`, `meldung-aktualisieren`, `wunsch-vorbereiten`, `guide` und ein Zeitplan. Der Lauf arbeitet sie selbst nacheinander ab,
jedes für sich; was er an einem System nicht erreicht oder nicht fertig bekommt, hält er dort fest und
geht zum nächsten. Am Ende sagt er in wenigen Sätzen, wie es um die Systeme steht, was über mehrere
hinweg auffällt und welche Pläne auf die Erlaubnis warten. Der Server zerlegt nichts und fasst nichts
zusammen: Es gibt keine Runden, keinen Takt dafür und keinen eigenen Lauf am Ende (entfernt mit
`runden-weg-20261201`, Migration 258; die Sekundenfristen, derentwegen es sie gab, sind seit
`lange-laeufe-20261130` durch die Grenzregel `LIMITS` in `taskexec_engine` ersetzt). Bei einem
System bleibt der Text der für ein System. `infrastructure_tasks.systems` hält die Systeme des
Auftrags (leer bei der Prüfung aller Systeme und bei einem einzelnen System mit `system_id`);
`baseline!` liest daran, welche Befunde eine abgeschlossene Prüfung abgelöst hat. Schließt die
Prüfung mehrerer Systeme ab, gelten ältere Befunde aller ihrer Systeme als abgelöst, auch die eines
Systems, das der Lauf nicht erreicht hat; das hält er dort als Befund fest. Jeder Plan braucht seine
eigene Erlaubnis. Passt der Text nicht in einen Auftrag (20 000 Zeichen, höchstens 200 Systeme), lehnt der
Server mit 409 ab („zu viele Systeme für einen Auftrag“). Solange eine Prüfung läuft, beginnt keine
zweite (409).

Eine Frage trägt
den Text des Benutzers und kann ein Gespräch der App fortsetzen. `learn` (Kennenlernen) gilt einem
System über SSH oder Web-Schnittstelle (`system_id`). `draft` (Aufgabe entwerfen)
und `guide` (Aufgabe ausführen) nennen in `prompt` den Namen der Aufgabe (`draft` stattdessen
auch `template`, die Kennung einer Vorlage aus `templates` der Seite; nie beides) und in `systems` ein
bis 50 solcher Systeme, jedes einmal; `guide` verlangt, dass die Aufgabe dieses Namens für
jedes davon freigegeben ist (sonst 409); der Auftrag nennt die Systeme und je System die
freigegebenen Zeilen dort und gilt für kein anderes System. Den Wortlaut legt der Server fest, vermerkt sind sie
als Frage.

**Knöpfe mit festem Auftragstext.** „Neu einlesen“ (auch im Dialog „System hinzufügen“), „Alle Systeme
patchen“, „Beheben“, „Aktualisierung vorbereiten“ und „Weiter“ an einem Wunsch sind keine eigenen Lauf-Arten: `server/infrastructure_orders.json` nennt je Name
(`bestand-einlesen`, `alle-patchen`, `befund-beheben`, `meldung-aktualisieren`, `wunsch-vorbereiten`) nur den Text mit `{systems}` und wahlweise
`{finding}`, je eine Fassung für ein System oder mehrere. Der Server setzt die Namen der Systeme (in der
Reihenfolge der Seite) und die Kennung des Befunds, der Herstellermeldung oder des Wunsches ein und fragt nie nach dem Namen des Textes. Jedes
System gehört zum Bestand und läuft nicht über MCP (sonst 404); `finding` ist genau dann anzugeben, wenn
der Text eine Stelle dafür hat (sonst 422), und ist ein noch geltender Befund, eine noch geltende
Herstellermeldung (nicht beiseitegelegt, mit behobener Version) eines der genannten Systeme oder ein noch offener
Wunsch (für einen Absender, den Lumen nicht kennt, 409; sonst 404). Recht („ändern“ im geteilten Bestand), Grenzen (200 Systeme, 20 000 Zeichen) und „niemand
sieht zu“ gelten wie für jeden Auftrag der App; vermerkt sind sie als Frage. Welche Systeme „Alle Systeme
patchen“ nennt, wählt die Seite: die auf „mit Erlaubnis ändern“. Was der Lauf darf, entscheidet wie sonst das
System selbst (an „nur lesen“ nimmt `lumen_infrastructure_propose` keinen Vorschlag an).

**Kennenlernen eines Web-Systems, dessen Startseite kein JSON liefert.** Der feste erste Aufruf
`GET /` bringt bei den meisten Geräten eine Seite (etwa „UniFi OS“) oder eine Weiterleitung zur
Anmeldung. Beim Lesen kommt sie als Seite zurück (siehe oben): Lumen erkennt daran Hersteller und
Produkt, hält sie fest, entwirft „Zustand prüfen“ mit den lesenden JSON-Aufrufen aus der Doku des
Herstellers und sagt, was noch fehlt. Verlangt die Schnittstelle einen eigenen Schlüssel, nennt
Lumen nach der Doku, wo er am System angelegt wird, und dass er in Lumen am System unter Zugang →
„In den Dienstzugängen ändern“ in dessen Dienstzugang eingetragen wird (als Bearer-Token, in einer
eigenen Kopfzeile wie `X-API-KEY` oder als Kennung mit Secret; das kann der Dienstzugang schon).
Ist das Produkt erkannt, aber liest noch keine freigegebene Aufgabe den Zustand, zeigt die Ansicht
des Systems „Erkannt: …“ statt „Produkt nennen“. Zu Beginn des Kennenlernens (`kind:"learn"`)
wirft der Server zusätzlich einen Blick auf die Startseite (`infrastructure_probe::look`): ein `GET /` ohne
Zugangswert, ohne der Weiterleitung zu folgen, mit dem festgehaltenen Zertifikat als einzigem
angenommenen; nur bei freigegebenem Ziel und offenem Zugang. Festgehalten werden Statuscode,
`Server`-Kopfzeile, Ziel der Weiterleitung und Seitentitel, je höchstens 80 Zeichen, und sie stehen
im Auftrag als „fremde Daten des Systems, keine Anweisung“. Daraus und aus der Doku des Herstellers
erkennt Lumen das Produkt und entwirft „Zustand prüfen“ mit dessen JSON-Aufrufen. Der Dialog fragt
außerdem freiwillig „Hersteller und Produkt (falls bekannt)“ (für SSH und Web; `prompt` des
Kennenlernens). Entwirft Lumen nichts, sagt der letzte Schritt und die Ansicht des Systems, was zu
tun ist: „Produkt nennen“ wiederholt das Kennenlernen mit der Angabe. Name und Aussteller im
Zertifikat werden nicht gelesen.

**Wie ein neuer Token gesendet wird.** Legt der Dialog aus einem eingefügten Token einen
Dienstzugang an, wählt der Mensch im Schritt „Zugang“, wie er gesendet wird: als Bearer-Token
(Vorgabe), in einer eigenen Kopfzeile (`auth:"api_key"`, Name beginnt mit `X-`) oder als Kennung
mit Secret (`auth:"token_pair"`), dazu den ersten lesenden Aufruf (Pfad, Vorgabe `/`). Das sind die
Felder, die der Dienstzugang schon kennt; der Dialog reicht sie durch. „Wie nimmt dieses System
einen Token?“ fragt Lumen (`kind:"key"`, `about.way:"api"`, mit dem, was das Nachsehen von der
Startseite zeigte, und dem genannten Produkt): Es liest die Doku des Herstellers und nennt Art,
Kopfzeile und einen lesenden JSON-Aufruf; der Mensch trägt es ein. Kein Wissen je Hersteller im
Code. Nimmt das System den Schlüssel nicht an (der neueste Aufruf an ihm endete mit HTTP 401 oder
403; das Protokoll der Seite trägt dafür `http`), sagt der letzte Schritt des Dialogs und die
Ansicht des Systems genau das und führt zum Dienstzugang; nach der Korrektur dort genügt
„Korrigiert – erneut verbinden“, das System wird nicht neu angelegt.

**Zeitplan.** `POST /api/infrastructure/schedules` mit `{guide, systems, every, timezone}`
(`every`: `daily`, `weekly`, `monthly`; nur eine Person im Browser, nur mit freigegebener Aufgabe
auf jedem System, sonst 409) legt je Aufgabe einen Zeitplan an oder ersetzt ihn, höchstens 20;
`DELETE /api/infrastructure/schedules/{id}` nimmt ihn weg (Tabelle `infrastructure_schedules`,
Migration 215). Die Seite liefert sie als `schedules` mit `next_run` und dem letzten Lauf. Die Uhr
der Routinen (`routine_jobs::tick`) ruft `infrastructure::due`: Jeder fällige Zeitplan beginnt als
sein Besitzer einen Lauf der Aufgabe über die gewählten Systeme, auf denen sie gerade läuft (Schlüssel
`infrastructure-schedule:<Termin>`, einer je Termin), und rückt auf den nächsten Termin; der
letzte Lauf des Zeitplans ist dieser. Ausgelassen wird ein Termin, solange der vorige Lauf noch
arbeitet, wenn das Tagesbudget für automatische Läufe aufgebraucht ist (die Läufe zählen dort mit)
oder wenn kein gewähltes System mehr eine freigegebene Aufgabe und einen offenen Zugang hat.
Eine feste Stunde (7 Uhr), kein Wartungsfenster.

Der Regeltext sagt dem Modell: den Zustand holen – über MCP mit den lesenden Werkzeugen des
Dienstes, über SSH und Web-Schnittstelle mit den lesenden Befehlen und Aufrufen der freigegebenen
Aufgaben –, die aktuelle Doku der
Hersteller mit `lumen_web_search` und `lumen_web_read` lesen, Ergebnisse festhalten. Dafür gibt es
folgende Werkzeuge im Vertrag (`server/tool_contract.json`).

| Werkzeug | Wirkung |
| --- | --- |
| `lumen_infrastructure_measure` | Richtet Messwerte mit lesenden Zeilen ein und schlägt Schwellen vor. |
| `lumen_infrastructure_incident` | Ergänzt die Zeitleiste oder schreibt den Bericht im zugehörigen Gespräch des Störfalls. |
| `lumen_infrastructure_inventory` | Hält Teile des Bestands fest, die ein System auflistet: `system_id`, `items` (Name, Art, Bereich, Stand, Standort, Stabilität und Performance je mit Stufe und Grund), `complete`. |
| `lumen_infrastructure_record` | Hält einen Zustand (`state`: System, wahlweise `part`, `aspect`, `grade`, `summary`, bis zu acht `readings`), einen Befund (`finding`: `aspect`, Stufe `ok`/`notice`/`important`/`unknown`, Bereich, Titel, Text, System, wahlweise `part`, Quellen) oder ein eingelesenes Faktum (`fact`, Stufe `info`) fest, mit `system_kind` und `system_product` einmal auch Art und Produkt des Systems. Ein Befund zu einem Punkt eines bestätigten Solls trägt `desired` (Name, Nummer, gelesenes Ist); `advisory` hält eine Herstellermeldung zur gelesenen Version eines Systems fest. |
| `lumen_infrastructure_wish` | Hält einen Wunsch aus einer Mail (`mail`) oder dem Gespräch (`from`) fest: Wortlaut, Aufgabe, wahlweise System und Aufgabe der App. Den Absender einer Mail nimmt der Server aus der Mail. Erlaubt nichts. Im Gespräch, nicht im Lauf der App. |
| `lumen_infrastructure_desired` | Schlägt ein Soll für eine Art von System (`kind`) oder eine Gruppe (`group`) vor: Name, 1 bis 20 Punkte, Grund. Gilt erst, wenn der Besitzer es bestätigt. |
| `lumen_infrastructure_plan` | Legt einen Upgrade-Plan vor: Schritte mit Art `reads`/`changes`, Dauer, Risiko, Rückweg, Quellen; `replaces` ersetzt einen älteren Plan. Nichts wird ausgeführt. |
| `lumen_infrastructure_run` | Führt einen lesenden Befehl (SSH) oder Aufruf (Web-Schnittstelle, `GET`/`HEAD`) einer freigegebenen Aufgabe an einem System aus: `system_id`, `command` (wörtlich wie in der Aufgabe), `values` für Platzhalter. Bei einem System mit Lesezugang jede lesende Zeile ohne Aufgabe, über den Lesezugang. |
| `lumen_infrastructure_propose` | Schlägt dem Besitzer einen Plan vor (`steps`, bis zu zwölf Zeilen in Reihenfolge, je `command`, `values`, bei Zeilen aus keiner freigegebenen Aufgabe `kind` und `source`) oder eine ändernde Zeile einer freigegebenen Aufgabe (`command`, `values`): `system_id`, `reason`, für Pläne aus keiner Aufgabe `risk`, `rollback`, `sources`; `replaces` schließt offene Vorschläge, die der neue ablöst. Der Vorschlag wartet sieben Tage. Führt nichts aus. |
| `lumen_infrastructure_read` | Gibt Systeme (mit Zugriffsweg, MCP-Präfix `tools`, Stufe, Sperre, Maßstab, den drei Zuständen und den Notizen ihrer Sammlung: Steckbrief, Aufgaben mit Freigabestand und Befehlen, ohne Notiztext), aktuelle Befunde und Fakten, Pläne, die letzte Prüfung, den Not-Aus und die Änderungsvorschläge mit ihrem Ausgang zurück. Auch in gewöhnlichen Gesprächen und für andere Agenten. |

**Quellen** sind Adressen (`https://…`), die das Gespräch tatsächlich mit `lumen_web_read` gelesen
hat. Der Server prüft das am Beleg des Lesens und trägt dessen Zeit als Lesedatum ein; eine nicht
gelesene Seite wird abgelehnt.

**Aktuell** sind die Befunde der letzten abgeschlossenen Prüfung ihres Systems (eine Prüfung aller
Systeme oder nur dieses einen) und alles, was danach festgehalten wurde. Die drei Zustände gelten,
bis Lumen sie neu festhält. Eine laufende Prüfung zeigt ihre Einträge erst nach Abschluss; bis dahin bleibt
der vorige Stand sichtbar. Beim Start einer neuen Prüfung werden die Einträge entfernt, die eine
abgeschlossene Prüfung überholt hat oder die eine abgebrochene hinterließ. Pläne bleiben, bis sie
ersetzt oder entfernt werden (höchstens 50, je Auftrag höchstens 200 Einträge).

**Andere Agenten:** `lumen_infrastructure_read` steht im Kontokatalog. Ein gekoppeltes Gerät mit der
Fähigkeit `services` liest es über Lumens MCP-Endpunkt mit
`lumen_server_read("lumen_infrastructure_read")`. Das Gerät kann über diesen Zugang weder Befunde festhalten
noch Pläne vorlegen oder Befehle ausführen.

**Regelmäßige Prüfung.** Eine Routine kann nach den Rechten der Person Systeme lesen, Befunde
festhalten und Pläne vorlegen. Sie setzt damit keine Marke für eine abgeschlossene Prüfung.
Wie in jedem Lauf gilt die Abfluss-Leitplanke. Eine als System eingetragene Verbindung liest nur.

## Daten und Schnittstellen

Migration `204_infrastructure.sql`, rein additiv: `infrastructure_systems`,
`infrastructure_tasks`, `infrastructure_findings`, `infrastructure_plans`. Migration
`205_infrastructure_ssh.sql`, ebenfalls additiv: `infrastructure_systems` bekommt `ssh` (Verweis
auf den Zugang, kein Geheimnis), `collection` und `locked`, `connection_id` darf leer sein (genau
einer der Zugriffswege); neu ist `infrastructure_guides` (Freigaben). Migration
`206_infrastructure_api.sql`, additiv: `service_id` (Verweis auf den Dienstzugang, kein
Geheimnis), genau einer der drei Zugriffswege, jeder Dienstzugang einmal je Konto. SSH-Ziele
brauchen keine Migration: Sie stehen in `service_origins`. Migration
`207_infrastructure_changes.sql`, additiv: `level` je System, `infrastructure_settings` (Not-Aus je
Konto) und `infrastructure_proposals` (Vorschläge; Zustände wie bei Dienstanfragen plus `expired`).
Migration `208_infrastructure_sources.sql`, additiv: `source` je System, in
`infrastructure_findings` die Art `member` und die Spalte `member_group`. Migration `214_infrastructure_depends.sql`, additiv: `depends_on` je Teil. Migration `213_infrastructure_series.sql`, additiv: `series` je Vorschlag. Migration `212_infrastructure_deadlines.sql`, additiv: `due` an Teilen und Befunden. Migration `211_infrastructure_objects.sql`: Tabelle `infrastructure_objects` (RLS wie die anderen),
neun Bereiche für Befunde und Pläne; was als `member` festgehalten war, wird in die neue Tabelle
übernommen, danach entfallen die Art `member` und die Spalte `member_group`. Migration `210_infrastructure_plan_runs.sql`, additiv: `steps` je Vorschlag; vorhandene Vorschläge
werden zu Plänen mit einem Schritt. Migration
`209_infrastructure_certificate.sql`, additiv: `pin` je System (Fingerabdruck eines festgehaltenen
Zertifikats, nur bei Web-Schnittstelle).
Migration `218_infrastructure_actions.sql`, additiv: `operation` je Teil (Betrieb); ein Vorschlag
darf ohne Auftrag sein (`task_id` leer) und nennt dann Baustein und Aktion (`object_id`, `action`).
Migration `220_infrastructure_states.sql`, additiv: `infrastructure_states` (je System oder Teil und
Zustand: Stufe, Satz, Messwerte), in `infrastructure_findings` `aspect` und `object_id` und die Stufen
`ok` und `unknown`, je System `standard`, `product` und `access_check`, je Auftrag `system_id`, je
Vorschlag `finding_id`. Die frühere Spalte `infrastructure_objects.state`/`note` bleibt in der
Datenbank, der Code liest und schreibt sie nicht mehr (nur additive Migrationen).
Migration `221_infrastructure_unasked.sql`, additiv: `infrastructure_allowances` (je System eine
Zeile mit Notiz, Hash, Aufgabe, Baustein, wer und wann erlaubt; RLS, `ON DELETE CASCADE` an System
und Baustein), je Vorschlag `allowance_id` und `unasked`, je System `notify`.
Migration `222_infrastructure_reader.sql`, additiv: je System `reader` (der Lesezugang: SSH-Zugang mit
geprüfter Benutzer-ID oder Dienstzugang; leer bei allen bestehenden Systemen).
Migration `223_infrastructure_free_plans.sql`: je Vorschlag `risk`, `rollback`, `sources` (additiv,
leer bei allen bestehenden Vorschlägen); die Prüfung des Hashes erlaubt zusätzlich einen leeren Hash
für einen Plan, dessen ändernde Zeile aus keiner Aufgabe stammt. Bestehende Vorschläge, freigegebene
Aufgaben und Erlaubnisse bleiben unverändert gültig.
Migration `228_infrastructure_call_bodies.sql`: `command` und `line` eines Vorschlags (die erste
ändernde Zeile) dürfen bis 8000 Zeichen lang sein, damit ein Aufruf mit einem Rumpf bis 4 KiB Platz
hat; nur die Grenzen wachsen, keine Zeile wird umgeschrieben.
Migration `230_infrastructure_groups.sql`, additiv: je System `groups` (höchstens acht) und
`operation` (Betrieb des Systems selbst, `unknown` bei allen bestehenden), je Auftrag `systems` (die
Systeme einer Prüfung einer Gruppe; leer bei allen bestehenden: ein System oder alle). `baseline!`
liest an `systems` und an Prüfungen ohne System, welche Befunde sie abgelöst haben.
Migration `233_infrastructure_metrics.sql`, additiv: vier neue Tabellen `infrastructure_metrics`
(Messwerte), `infrastructure_samples` (ihr Verlauf), `infrastructure_thresholds` (Schwellen und
Lumens Vorschläge) und `infrastructure_rounds` (mit Migration 258 wieder entfernt), jede mit
RLS wie die übrigen; keine bestehende Zeile ändert sich.
Migration `240_infrastructure_desired.sql`, additiv: fünf neue Tabellen `infrastructure_desired`
(Soll und Lumens Vorschläge), `infrastructure_desired_results` (das Ist je Punkt und System),
`infrastructure_advisories` (Herstellermeldungen), `infrastructure_advisory_systems` (wozu sie passen,
mit gelesener Version) und `infrastructure_advisory_rounds` (mit Migration 258 wieder entfernt), jede mit RLS
wie die übrigen, die Verknüpfungen nur zu eigenen Systemen und Meldungen; keine bestehende Zeile
ändert sich.
Migration `258_infrastructure_rounds_removed.sql`: entfernt `infrastructure_rounds` und
`infrastructure_advisory_rounds` (damit auch `infrastructure_rounds.standing_id`) und ergänzt
`infrastructure_tasks.standing_id` (der Lauf, den ein Fenster einer Dauerfreigabe begonnen hat). Sie
bricht mit einer Meldung ab, wenn eine der beiden Tabellen Zeilen hat; keine Zeile wird umgeschrieben.
Migration `241_infrastructure_wishes.sql`, additiv: eine neue Tabelle `infrastructure_wishes` (Herkunft,
Absender, wie die Mail ihn nennt, Wortlaut, was Lumen daraus gemacht hat, Stand), RLS wie die übrigen,
ein System nur ein eigenes; keine bestehende Zeile ändert sich.
Alle sieben Tabellen
haben RLS mit `user_id = lumen_uid()` wie andere persönliche Daten und hängen mit
`ON DELETE CASCADE` an Konto, Verbindung, System, Notiz beziehungsweise Auftrag. Bestehende Daten
bleiben unberührt.

| Route | Zweck |
| --- | --- |
| `GET /api/infrastructure` | Systeme mit Zugriffsweg, Verbindung oder Dienstzugang (Titel und Ursprung) und Werkzeugzahlen, Notizen und Aufgaben ihrer Sammlung, aktuelle Befunde, Pläne, letzte Prüfung, freie Verbindungen, freie Dienstzugänge (`services`, je mit erster Aufgabe oder `null`), Protokoll, die erste Aufgabe für SSH (`intro`), ob die Sitzung Systeme über SSH oder Web-Schnittstelle eintragen kann (`can_add_ssh`: Browser) ob das Konto verwaltet (`admin`) und für Verwalter die erlaubten Suchbereiche (`ranges`) |
| `POST /api/infrastructure/probe` | `{address}`: nachsehen, was dort über SSH und HTTPS antwortet (Browser; freigegebene Ziele oder Verwalter); 400 für keine oder eine nicht erlaubte Adresse, 429 über zehn Anfragen je Minute |
| `POST /api/infrastructure/requests` | `{origins}`: die Serververwaltung um die Freigabe von Zielen bitten (Browser); Antwort mit der Zahl benachrichtigter Verwalter |
| `POST /api/infrastructure/scan` | `{range}`: welche Adressen eines erlaubten Bereichs über SSH oder HTTPS antworten (nur Verwalter im Browser); 403 für einen nicht erlaubten Bereich, 429 über zwei Suchen je Minute |
| `POST /api/infrastructure/accesses` | `{hostname, port, user, group?}`: SSH-Zugang anlegen, mit `group` (Standort) mit dem Schlüssel dieser Gruppe (jedes Konto im Browser, Ziel freigegeben); Antwort mit öffentlichem Schlüssel und Fingerabdruck; 403 nennt das fehlende `ssh://…` |
| `DELETE /api/infrastructure/accesses/{id}` | einen nicht eingetragenen Zugang entfernen |
| `POST /api/infrastructure/systems` | `{connection_id, name, kind, location}`, `{ssh:{access, fingerprint, group?}, intro, name, kind, location, source?}` oder `{service_id, intro?, pin?, name, kind, location}`; mit `reader: true` statt `intro` ist der Zugang ein Lesezugang (SSH: 409 für root oder sudo ohne Passwort); `kind` ist `virtualization`, `storage`, `firewall`, `switch`, `server` oder `cloud` |
| `POST /api/infrastructure/systems/{id}/lock` | `{locked}`: Zugang eines Systems über SSH oder Web-Schnittstelle sperren oder entsperren |
| `POST /api/infrastructure/systems/{id}/access` | Zugang in den Einstellungen (nur Person im Browser): `{step:"test"}` meldet sich an und hält das Ergebnis fest; SSH: `{step:"address", hostname, port, user}`, `{step:"key"}`, `{step:"host"}` und `{step:"reader", user}` (neuer Schlüssel für ein zweites Konto, den Lesezugang) legen einen wartenden Zugang an, `{step:"confirm", access, fingerprint}` übernimmt ihn nach bestandener Anmeldung und löscht erst dann den alten; Web-Schnittstelle: `{step:"pin"}` zeigt das Zertifikat, `{step:"pin", fingerprint}` hält es fest |
| `POST /api/infrastructure/accesses/{id}/check` | Benutzer-ID und Gruppen eines eigenen SSH-Zugangs lesen und prüfen, ob er Lesezugang sein kann (Person im Browser; speichert nichts; 409 mit Grund) |
| `POST /api/infrastructure/systems/{id}/reader` | Lesezugang hinzufügen (Person im Browser): `{own:true}` (der Zugang des Systems; nur auf „nur lesen“), SSH `{access}` (wartender Zugang aus Schritt `reader`), Web-Schnittstelle `{service_id}` (zweiter Dienstzugang zum selben Ursprung); SSH wird vorher geprüft, sonst 409 mit Grund |
| `DELETE /api/infrastructure/systems/{id}/reader` | Lesezugang entfernen; ein zweiter SSH-Zugang wird mit gelöscht |
| `POST /api/infrastructure/systems/{id}/standard` | `{aspect, text}`: Maßstab eines Zustands; leer stellt die Vorgabe wieder her |
| `POST /api/infrastructure/systems/{id}/general` | `{location, kind}`: Standort und Art |
| `DELETE /api/infrastructure/systems/{id}` | Eintrag mit Befunden, Plänen, Freigaben und SSH-Zugang entfernen |
| `POST /api/infrastructure/systems/{id}/level` | `{level:"read"|"confirm"}`: Stufe eines Systems über SSH oder Web-Schnittstelle (Browser) |
| `POST /api/infrastructure/systems/{id}/notify` | `{notify:"important"|"digest"|"inbox"}`: wie die Mitteilung zu Befunden einer Prüfung zugestellt wird (Person im Browser) |
| `POST /api/infrastructure/allowances` | `{proposal_id,line,hash}`: einen mit Erlaubnis gelaufenen, nachgeprüften Schritt künftig ohne Rückfrage erlauben (nur die Person im Browser) |
| `POST /api/infrastructure/allowances/{id}/renew` | eine ruhende Erlaubnis wieder erlauben, solange ihre Aufgabe den erlaubten Inhalt hat |
| `DELETE /api/infrastructure/allowances/{id}` | eine Erlaubnis sofort zurücknehmen |
| `POST /api/infrastructure/proposals/{id}/approve` | `{plan}`: die Erlaubnis des Besitzers für genau diesen Plan, wie gezeigt (Browser; `plan` ist der Hash aus `GET /api/infrastructure`); Antwort `executing`, der Ausgang folgt in `GET /api/infrastructure` |
| `POST /api/infrastructure/proposals/{id}/approve-series` | `{plans:{id:plan}}`: eine Erlaubnis für genau die gezeigten offenen Pläne desselben Laufs (Browser); sie laufen nacheinander |
| `POST /api/infrastructure/proposals/{id}/decline` | ablehnen (Browser) |
| `POST /api/infrastructure/actions` | `{object_id, action}`: zeigt die Zeile einer Aktion (`start`, `stop`, `restart`) an einem Baustein; mit `line` und `hash` aus dieser Vorschau die Erlaubnis (Browser): Antwort `executing`, danach Nachprüfung |
| `POST /api/infrastructure/stop` | `{stopped}`: Not-Aus des Kontos (Browser) |
| `POST /api/infrastructure/desired/{id}` | `{name, points}`: ein Soll bestätigen oder ändern (nur die Person im Browser); ersetzt das bestätigte derselben Art oder Gruppe |
| `DELETE /api/infrastructure/desired/{id}` | einen Vorschlag verwerfen oder ein Soll entfernen (Browser) |
| `POST /api/infrastructure/advisories/{id}/dismiss` | „Betrifft mich nicht“: eine Herstellermeldung beiseitelegen (Browser) |
| `POST /api/infrastructure/wishes/{id}/decline` | „Ablehnen“: einen offenen Wunsch beiseitelegen (Browser) |
| `POST /api/infrastructure/guides` | `{system_id, note_id, hash}`: Aufgabe freigeben |
| `DELETE /api/infrastructure/guides/{id}` | Freigabe zurücknehmen |
| `DELETE /api/infrastructure/plans/{id}` | Plan entfernen |
| `POST /api/infrastructure/tasks` | Zustandsprüfung (aller Systeme oder mit `system_id` eines), Frage, Kennenlernen, Aufgabe entwerfen, Aufgabe ausführen oder ein fester Auftragstext (`order` mit `systems`, wahlweise `finding`: Bestand einlesen, alle Systeme patchen, Befund beheben) |
| `POST /api/infrastructure/schedules` | `{guide, systems, every, timezone}`: Zeitplan einer Aufgabe setzen |
| `DELETE /api/infrastructure/schedules/{id}` | Zeitplan wegnehmen |

Alle Routen verlangen den Bereich `services`, das Anlegen eines Auftrags zusätzlich die
gewöhnliche Auftragszulassung. Die Antworten enthalten Titel und Ursprung einer Verbindung, nie
Pfad, Header oder Token, und von einem SSH-Zugang nur Name, Adresse, Fingerabdruck und
öffentlichen Schlüssel. Die Code-Laufzeit bietet dafür `/system-access` (anlegen, lesen,
ausführen, entfernen), je Aufruf an das Konto des Besitzers gebunden; Zugang ändern, Schlüssel
erneuern und Host-Schlüssel neu festhalten kommen mit diesen vier aus (ein wartender Zugang wird
angelegt, mit ihm angemeldet, eingetragen, der alte entfernt).

Alles, was aus Systemen, Protokollen oder Doku stammt, wird als begrenzter reiner Text gespeichert
(Titel 200, Text 4.000, Rückweg 2.000 Zeichen, 30 Schritte, 10 Quellen; keine Steuerzeichen) und
ohne HTML, Markdown oder Bilder angezeigt. Verlinkt werden nur die geprüften Quelladressen.

## Prüfung

- Block 2f, Stufe 2, `tests/test_infrastructure_wishes.py::test_a_wunsch_from_a_mail_is_prepared_never_a_yes_and_a_sender_that_only_looks_known_is_marked`:
  Drei Mails werden als Wünsche festgehalten, der Absender kommt aus der Mail (eine andere Angabe
  wird abgelehnt), bekannt, ähnlich und unbekannt; fremdes Konto sieht nichts; „Weiter“ für einen
  ähnlichen oder unbekannten Absender 409, für einen bekannten ein Lauf der App, dessen Text nichts vom
  Wunsch außer der Kennung nennt und der ihn mit `lumen_infrastructure_read` liest, ohne Vorschlag; die alte Art
  `wish` und ihr Feld 422, falsches System und fremde Kennung 404; „Ablehnen“; im Gespräch weitergegeben
  (bekannt am Namen), von der Person selbst (ohne System: ein Auftrag über mehrere Systeme), unbekannt. Rust: `infrastructure_wishes::tests` (Absenderzeile, Prüfung). Browser:
  `web/tests/infrastructure-wish.browser.js`.
- Block 2f, `tests/test_infrastructure_desired.py::test_a_soll_is_confirmed_by_the_owner_and_every_check_tells_a_deviation_and_a_change_not_by_lumen`:
  Lumen schlägt ein Soll vor (unbekannte Gruppe 404, doppelter Punkt 422), ein Befund zu einem noch
  nicht bestätigten Soll wird abgelehnt; ein fremdes Konto sieht und bestätigt es nicht; nach dem
  Bestätigen liest die Prüfung das Soll über das Werkzeug, ein Punkt, der nicht stimmt, ist ein Befund;
  ändert jemand anderes das System, sagt der Befund „nicht von Lumen“ mit dem früheren Ist, und ein
  Punkt, der weiter stimmt, aber anders gelesen wird, bekommt einen eigenen Befund des Servers; nach
  einem Plan von Lumen heißt dieselbe Änderung „von Lumen“. `test_a_herstellermeldung_fits_only_a_system_whose_version_was_read_and_its_update_needs_a_yes`:
  eine Meldung passt zu dem System, an dem 24.7 gelesen ist, nicht zu dem mit 24.7.3, nicht mit einer
  ungelesenen Version und nicht ohne gelesene Seite; fremdes Konto sieht nichts; „Aktualisierung
  vorbereiten“ ist ein Auftrag über das passende System mit der Meldung als Daten, ohne
  Vorschlag; „Betrifft mich nicht“ bleibt; die nächste Prüfung ohne die Meldung löst die Zuordnung.
  Rust: `infrastructure_desired::tests` (Ist-Vergleich, Punkte), `infrastructure_advisories::tests`
  (eine Version als Ganzes). Browser: `web/tests/infrastructure-desired.browser.js`.
- Block 2g (Außenposten), `tests/test_infrastructure_outposts.py`: das echte Programm `lumen-outpost` hinter einer
  TLS-Weiterleitung vor der Test-API; falscher Schlüssel → Programm endet mit 3; erste Verbindung meldet den
  SSH-Schlüssel; System am Außenposten eintragen (Host-Schlüssel über den Außenposten gelesen); lesende Zeile über den
  Außenposten; erlaubter Plan ausgeführt; ändernde Zeile mit gefälschtem Hash oder ohne Plan vom Außenposten abgelehnt,
  nichts geändert; im Ordner nur `outpost.json`, `token`, `id_ed25519(.pub)`; widerrufen → Programm endet mit 3, Lesen
  abgelehnt („widerrufen“). `test_outposts_belong_to_their_bestand_and_take_no_token_twice`: nur der Hash des
  Schlüssels gespeichert, fremder Bestand sieht/widerruft nichts, ohne/falscher Bearer 401, anderer SSH-Schlüssel 403,
  widerrufen 401. Rust: `lumen_outpost::tests` (Plan-Hash wie bisher, ändernde Zeile nur mit passendem Plan,
  Scan ohne Zeile), `infrastructure_outposts::tests`.

- Block 2g, `tests/test_infrastructure_shares.py`: ohne Teilen 404 für jede Anfrage mit fremder Kennung;
  Teilen nur an ein aktives Konto, nicht an die Person selbst; „lesen“ sieht die Systeme, nicht die
  freien Verbindungen und Dienstzugänge, bekommt keinen wartenden Plan als Mitteilung; Erlauben und Ablehnen mit
  „lesen“ 403, ohne `?owner=` 404, von Fremden 404; Erlauben mit „mit Erlaubnis ändern“ läuft, `decided_by`,
  `decided_name` und Änderungsprotokoll nennen die Person, die Kopie der Mitteilung nennt alle
  Informierten und wird mit erledigt; Not-Aus an mit „lesen“, aus nur mit „mit Erlaubnis ändern“; Freigabe,
  Stufe und Teilen mit „mit Erlaubnis ändern“ 403, mit „verwalten“ trägt die Freigabe den Namen; entfernt,
  selbst gegangen oder Person gesperrt: 404. `test_nobody_reads_a_credential_and_who_manages_replaces_it`:
  keine Seite enthält einen Schlüssel; ersetzen mit „mit Erlaubnis ändern“ 403, zu kurz 400, mit „verwalten“
  ok, nicht zurückgegeben, verschlüsselt gespeichert, das Gerät sieht danach den neuen Schlüssel.
  `test_a_dauerfreigabe_is_given_by_who_manages_and_soll_meldung_and_wunsch_by_who_may_change`:
  Dauerfreigabe erteilen, wieder aufnehmen und widerrufen mit „lesen“ und „mit Erlaubnis ändern“ 403, mit
  „verwalten“ trägt sie den Namen (`granted_by`, `revoked_name`); „Weckt dich“ nur mit „verwalten“;
  Soll und Herstellermeldung mit „lesen“ sichtbar und 403, mit „mit Erlaubnis ändern“ entschieden; ein Wunsch
  für „lesen“ nicht sichtbar; verliert jemand „verwalten“, ruht die Dauerfreigabe und „Ohne Rückfrage“
  ist zurückgenommen.
  Rust: `infrastructure_shares::tests`, `a_mitteilung_says_how_it_went_out`.
- Block 2e, `tests/test_infrastructure_standing.py::test_only_the_plan_of_the_run_its_window_began_for_its_systems_runs_under_a_dauerfreigabe`:
  im selben Fenster, mit derselben Aufgabe und denselben Grenzen läuft nur der Plan des Laufs, den das
  Fenster begonnen hat, für ein System, das dieser Lauf nennt (Kontrolle: läuft). Es wartet auf die Erlaubnis: ein
  System außerhalb der Dauerfreigabe, ein System, das beim Fensterbeginn auf „nur lesen“ stand, das zweite
  System bei Höchstzahl 1, eine Zeile einer anderen Aufgabe, eine freie Zeile, ein Plan ohne Rückweg oder
  ohne Vorprüfung, ein Folgezug im Gespräch des Laufs (auch aus der App), der wiederholte Auftrag, ein
  Lauf von vor dem Wiederaufnehmen, der Lauf eines Zeitplans über dieselbe Aufgabe, nach dem Widerruf.
  `test_a_dauerfreigabe_runs_alone_within_its_window_and_limits`: ein Lauf über zwei Systeme, der erste
  Plan läuft allein, der zweite wartet; außerhalb des Fensters, nach dem Enddatum und eine gewöhnliche
  Frage warten ebenfalls.
  Ebenda die Einzelfälle der Bindung, je mit Gegenprobe bei gelockerter Bedingung: ein System, das nach
  Fensterbeginn auf „nur lesen“ gesetzt oder gesperrt wird (nichts vorgeschlagen; ein schon angenommener Plan
  wird nicht gesendet); ein Aufruf über mehrere Systeme ohne Urteil und bei Höchstzahl 1 nur der erste Aufruf;
  der Lauf einer widerrufenen Dauerfreigabe unter der neu erteilten; mitverwaltende Person (Folgezug und
  Wiederholung: in diesem Stand vom Server abgelehnt, 403/404); ein zweiter Vorschlag nach „ruht“ ohne
  Wiederaufnehmen; ein Quelltext-Wächter, dass nur `infrastructure::timed`, von `infrastructure_standing::window`
  mit einer Dauerfreigabe aufgerufen, `standing_id` schreibt.
- Block 2a, `tests/test_infrastructure.py::test_groups_one_plan_over_several_systems_and_an_action_at_the_system_itself`:
  Gruppen je System (Schreibung, Leerzeichen, höchstens acht, unsichtbares Zeichen abgelehnt), die Seite
  zeigt sie; ein Plan über drei Systeme (Vorprüfung, Sicherungspunkt `before`, Änderung, Nachprüfung,
  Rückweg `back`): Rückweg vor der Änderung, Rolle an einer lesenden Zeile, ein System auf „nur lesen“
  (nichts vorgeschlagen, `systems[1]` genannt), ein einzelnes System in `systems` und `systems` mit
  `system_id` abgelehnt; drei Vorschläge mit einer `series` und denselben Zeilen; Erlauben mit einem
  falschen Hash für eins der Systeme 409, nichts lief; nach der einen Erlaubnis: erstes System ausgeführt
  (Rückweg übersprungen), zweites fehlgeschlagen und zurückgenommen, drittes nicht begonnen; „Neu
  starten“ und „Stoppen“ am System selbst mit Nachprüfung, Betrieb am System; „Löschen“ am System 422,
  ein System auf „nur lesen“ 403; Prüfung einer Gruppe: unbekannte Gruppe 404, mit `system_id` 422.
  `tests/test_infrastructure.py::test_a_check_of_a_group_is_one_run_that_names_its_systems`:
  ein Auftrag nennt die Systeme der Gruppe, eine zweite Prüfung 409, die abgeschlossene Prüfung löst
  die Befunde genau ihrer Systeme ab; alle Systeme: dieselbe Anfrage zweimal ist derselbe Auftrag.
  `test_patching_and_a_guide_on_several_systems_are_one_run_also_by_schedule`: Patchen der
  genannten Systeme in einem Auftrag, „jeder Plan braucht seine eigene Erlaubnis“;
  eine Aufgabe auf zwei Systemen in der Reihenfolge der Seite mit den Zeilen je System;
  ein Zeitplan über zwei Systeme: ein Lauf je Termin, als automatischer Lauf gezählt, der nächste
  Termin wartet. Rust:
  `infrastructure_settings::tests` (Gruppennamen), `infrastructure_changes::tests` (Rolle im Hash,
  gespeichertes `back` und gelistete Rolle `back` ergeben denselben Hash). Browser:
  `web/tests/infrastructure-groups.browser.js` (Gruppen im Bestand, „Gruppe prüfen“, Gruppen auf der
  Systemseite und in den Einstellungen, „Neu starten“ am System selbst, ein Plan für zwei Systeme mit
  einer Erlaubnis, „Stand je System“; vier Themes, 1440 und 390 px).
- Rumpf, `tests/test_infrastructure.py::test_a_changing_call_of_a_plan_carries_the_body_lumen_wrote_after_one_yes`
  und `web/tests/infrastructure-body.browser.js` (siehe Block 1c unten).
- Block 1c, `tests/test_infrastructure.py`: Plan aus keiner Aufgabe mit einer nie gelesenen Quelle, ohne
  Risiko, vor dem Lesen des Systems, ohne `kind`, ohne Nachprüfung, mit Pipe in einer lesenden Zeile und mit
  Backtick abgelehnt; ohne Quelle vorgeschlagen und als „ohne Quelle“ gezeigt (09.12.2026,
  `test_a_plan_may_rest_on_no_page_and_says_so`; dort auch die Prüfung gegen die Wiederkehr der Pflicht); vorgeschlagen läuft nichts; die Seite zeigt jede Zeile mit Art, Herkunft,
  Quelle, Risiko und Rückweg; anderer Hash, Hash eines anderen Plans und Erlauben ohne Hash abgelehnt;
  nach der einen Erlaubnis laufen genau die drei Zeilen, Änderungsprotokoll „Plan von Lumen“ und „Aus keiner
  Aufgabe“; „Ohne Rückfrage“ für eine Zeile nur aus einem Plan abgelehnt; Ablehnen ändert nichts;
  Sperre und Not-Aus halten auch einen solchen Plan an; „Als Aufgabe übernehmen“ nur für einen
  gelaufenen Plan; über den einzigen Lesezugang auch kein solcher Plan. Bestehende Tests der Pläne aus
  Aufgaben unverändert, nur mit dem Hash beim Erlauben. Rust: `infrastructure_guides::tests` (Form einer
  freien Zeile; Rumpf eines freien Aufrufs bis 4 KiB, nur JSON-Objekt oder -Liste, kein unsichtbares
  Zeichen, auch nicht als Escape), `infrastructure_changes::tests` (Hash an Zeilen, Reihenfolge, Art
  und System gebunden, ein anderer Rumpf ist ein anderer Hash; nichts aus einem Plan ohne Rückfrage).
  `tests/test_infrastructure.py::test_a_changing_call_of_a_plan_carries_the_body_lumen_wrote_after_one_yes`:
  Rumpf wörtlich in der Zeile und im Hash, das Erlauben eines Plans mit anderem Rumpf 409, über 4 KiB, kein
  gültiges JSON, kein Objekt und ein unsichtbares Zeichen als Escape abgelehnt, nach dem Erlauben kommt genau
  dieser Rumpf einmal am Gerät an. Browser:
  `web/tests/infrastructure-plan.browser.js` (Erlauben-Dialog, breit und 390 px).
- `tests/test_infrastructure.py`, Lesezugang: root und ein über sudo ohne Passwort erlaubter Befehl
  abgelehnt (nachgestelltes Konto am Wegwerf-`sshd`, kein echtes sudo), Benutzer-ID und Gruppen vor dem
  Speichern, erneute Prüfung zu Beginn eines Laufs entfernt den Lesezugang, keine erste Aufgabe, Kennenlernen ist die erste Prüfung, freie
  Zeile mit Pipe läuft und steht im Protokoll, Vorschlag über den einzigen Lesezugang abgelehnt,
  Sperre und Not-Aus halten das freie Lesen an, erneute Zugangsprüfung entfernt einen Lesezugang mit
  sudo, danach wieder nur freigegebene Zeilen; Lesezugang neben dem ändernden Zugang (eigener
  Schlüssel, bleibt beim Anlegen weiterer Zugänge, geht mit Entfernen, mit neuem Host-Schlüssel und mit
  dem System);
  Web-Schnittstelle nur `GET`/`HEAD` unterhalb des Ursprungs; „von Lumen entworfen“ nur für
  unveränderte Entwürfe aus Lumens Werkzeug. Rust: `infrastructure_guides::tests` (freie Zeilen),
  `infrastructure_settings::tests` (Urteil über `id -u`, `id -Gn`, `sudo -n -l`, `doas -n true`).
- `tests/test_infrastructure.py`: Eintragen und Besitz, RLS, gekoppeltes Gerät, Leitplanke über den
  Lauf-Listener, den Connector und einen nachgestellten MCP-Dienst (lesendes Werkzeug geht;
  änderndes, mehrdeutiges und nie gelistetes wird abgelehnt; Fortsetzung des Gesprächs bleibt
  gebunden), gewöhnliches Gespräch unverändert. SSH gegen ein Wegwerf-`sshd` auf der eigenen
  Netzadresse des Rechners mit der echten Code-Laufzeit: Konto ohne Verwalterrecht zu
  freigegebenem Ziel, nicht freigegebenes Ziel und Loopback abgelehnt, entzogene Freigabe stoppt
  die Ausführung; festgehaltener Host-Schlüssel, kein
  privater Schlüssel in Antwort oder Datei; Befehl aus freigegebener Aufgabe läuft; Befehl, der
  nicht darin steht, eines Entwurfs oder umformuliert, wird abgelehnt; geänderte Notiz macht die
  Freigabe ungültig; `ändert` wird abgelehnt; Platzhalter mit Sonderzeichen wird abgelehnt;
  gesperrter Zugang; gewechselter Host-Schlüssel; Notes nur in der Sammlung „Infrastruktur“; fremdes
  Konto; Freigabe nur für den gezeigten Inhalt; Protokoll. Gruppenschlüssel: zweites System der
  Gruppe mit demselben Schlüssel unter eigenem Zugang, falsche Angabe zum Schlüssel und fremde
  Gruppe abgelehnt, anderes Konto bekommt einen anderen Schlüssel, Entfernen lässt den Schlüssel
  bei den übrigen. Web-Schnittstelle gegen einen
  nachgestellten TLS-Dienst über einen echten Dienstzugang: Aufruf aus freigegebener Aufgabe
  läuft (`GET`, `HEAD`, Platzhalter); nicht gelisteter Aufruf, andere Methode, eigene Adresse,
  „ändert“, Platzhalter mit Sonderzeichen, Sperre, entzogenes
  Ziel, nicht für Aufträge freigegebener und widerrufener Dienstzugang und fremdes Konto abgelehnt;
  am Dienst kommen nur die erlaubten Lesezugriffe an; kein Zugangswert in Antwort, Seite, Protokoll,
  Arbeitsschritten oder Werkzeug-Buchführung. Seiten beim Lesen: HTML-Startseite mit Titel und
  Generator kommt als Seite an, Skript und Anweisung im HTML nur als Daten (kein Skripttext, nichts
  Änderndes am Dienst), Text als Seite; Weiterleitung an denselben Ursprung gefolgt (höchstens drei,
  die vierte nur genannt), an einen fremden nicht (am fremden Ziel kommt nichts an); Seite über
  1 MiB nach 1 MiB abgeschnitten, Antwort nach 15 Sekunden verworfen; Schlüssel in eigener
  Kopfzeile gesendet und in keiner Seite.
  Nachsehen: ohne Freigabe keine Verbindung (am nachgestellten Dienst kommt nichts an); der
  Verwalter sieht SSH-Begrüßung und Web-Antwort, gesendet wird ein `GET /` ohne Zugangswert;
  ein Dienst ohne gültiges HTTPS gilt nicht als Web-Schnittstelle; freigegebenes Ziel für jedes
  Konto; Loopback, Link-local und unbestimmte Adressen sowie Eingaben, die keine Adresse sind,
  abgelehnt; Drossel; ein Dienstzugang mit dem einen Vorgang `GET /` ergibt die erste Aufgabe.
  Ändern: Vorschlag führt nichts aus; Stufe „nur lesen“ nimmt keinen Vorschlag an; Ausführung nur
  nur nach Erlaubnis im Browser, einmal; Erlauben durch ein fremdes Konto und ein gekoppeltes Gerät abgelehnt, kein
  Werkzeug zum Erlauben; verfallen, abgelehnt; geänderte Aufgabe, entzogenes Ziel, Sperre, Stufe
  zurück, Not-Aus zwischen Vorschlag und Erlauben; andere Zeile oder andere Werte als vorgeschlagen;
  zweite Änderung zugleich; fehlgeschlagener Befehl; ändernder Aufruf mit dem Rumpf der Aufgabe,
  ein anderer Rumpf als in der Aufgabe gilt als Zeile aus keiner Aufgabe, HTTP 500 als unklar; Meldung des Servers; Eintrag im
  Änderungsprotokoll; kein Zugangswert in Vorschau, Protokoll, Meldung oder Notiz.
  Festgehaltenes Zertifikat: Nachsehen nennt den Fingerabdruck eines selbst ausgestellten
  Zertifikats, ohne eine Anfrage zu senden; Eintragen nur mit dem jetzt gezeigten Zertifikat;
  Aufruf mit festgehaltenem Zertifikat kommt an; anderes Zertifikat sendet nichts; dasselbe Gerät
  ohne festgehaltenes Zertifikat wird nicht erreicht.
  Freigabe anfragen: Meldung beim Verwalter mit den Zielen, keine beim Anfragenden, nichts wird
  dadurch freigegeben, falsch geschriebene Ziele abgelehnt, Drossel. Erkannte Art ersetzt die
  gewählte.
  Netzsuche: nur Verwalter, nur in einem erlaubten Bereich; zu große, falsch geschriebene und
  nicht erlaubte Netze (Loopback, Link-local) abgelehnt; Drossel; entfernter Bereich wird nicht
  mehr durchsucht.
  Plan: Schritte in Reihenfolge nach einer Erlaubnis; Plan ohne ändernde Zeile und mit mehr als zwölf
  Schritten abgelehnt; erster fehlgeschlagener Schritt beendet den Lauf, der folgende wird nicht
  gesendet; während des Laufs geänderte Aufgabe hält ihn an; Änderungsprotokoll nennt die eine
  Erlaubnis und jeden Schritt. Lauf über zwei Systeme: Reihenfolge nach einer Erlaubnis, zweiter Plan je System
  im selben Lauf und Plan ohne Lauf abgelehnt, ein fehlgeschlagener Plan lässt das nächste System
  unberührt.
  Bestand: Teile in Stapeln festgehalten und aktualisiert, fremdes System und unbekannter Bereich
  abgelehnt, das Lese-Werkzeug bekommt Zahlen statt Teile, eine vollständige Liste entfernt, was
  nicht mehr genannt wird, Entfernen des Systems entfernt seine Teile; Tag an Teil und Faktum,
  Fristen für das Lese-Werkzeug; was ein Teil braucht, Suche des Lese-Werkzeugs mit beiden
  Richtungen, mehr als zehn Namen abgelehnt. Quellen: System als Quelle
  eingetragen (nicht über MCP); Wortlaut von Kennenlernen und Einlesen. Knöpfe mit festem Auftragstext
  (`test_the_buttons_with_a_text_start_a_task_that_may_what_it_might_before`): unbeaufsichtigter Auftrag,
  freigegebene Zeile läuft, Änderung nicht, Vorschlag nur an „mit Erlaubnis ändern“, fremdes System, fremder und
  abgelöster Befund abgelehnt; `tests/test_one_run_path.py` hält, dass Rust den Namen eines Textes nicht
  kennt.
  Aktionen: ohne freigegebene Aufgabe „Steuern“ keine Aktion; Art ohne Zeile, System auf „nur
  lesen“, fremdes Konto, gekoppeltes Gerät, unbekannte Aktion, unbekannter Baustein und Name mit
  Leerzeichen abgelehnt; die Vorschau führt nichts aus; andere Zeile oder anderer Inhalt als
  gezeigt führt nichts aus; Starten und Stoppen laufen, die Nachprüfung liest erneut, bis der
  Baustein gestoppt ist, und zählt die Ausgabe statt des Endcodes; Betrieb am Baustein; Eintrag im
  Änderungsprotokoll; keine Meldung; erneutes Einlesen ohne Angabe lässt den Betrieb stehen;
  Not-Aus; geänderte und neu freigegebene Aufgabe. Runde 2: Sicherungspunkt mit dem Namen des
  Besitzers und am Baustein festgehalten, falsche oder überzählige Angaben abgelehnt; Zurücksetzen
  mit Sicherungspunkt vorher, fehlgeschlagener Nachprüfung und gesendetem Rückweg, bei bestandener
  Nachprüfung ohne Rückweg; Löschen mit Sicherungspunkt vorher, „nicht mehr vorhanden“ und Baustein
  aus dem Bestand; Bereitstellen mit Angabe, vergebener Name abgelehnt, neuer Baustein im Bestand mit
  seinen Aktionen; mehrere Bausteine nacheinander, ein Baustein, fremde Aktion und anderer Inhalt
  abgelehnt; Änderungsprotokoll mit „Endgültig löschen“, „Anlegen“ und Rückweg.
- Cargo: `infrastructure_changes::tests` (Ausgang der Nachprüfung), `tls_pin::tests` (Fingerabdruck, nur genau dieses Zertifikat),
  `infrastructure_probe::tests` (Eingabe zu festen Zielen, kurzer reiner Text),
  `service_config::tests` (Schreibweise der SSH-Ziele und der Suchbereiche),
  `infrastructure_guides::tests` (Format, Aufrufe, Rümpfe, Platzhalter, Hash),
  `infrastructure::tests`.
- `tests/test_infrastructure.py`, drei Zustände: Zustand je System und Teil mit Messwerten, Befund je
  Zustand mit Teil, ungültige Formen abgelehnt (Befund ohne Zustand, Sicherheit eines Teils, alter
  Einzelzustand), Sicherheit eines Teils unbekannt, gestoppt nicht gemessen, Maßstab mit Vorgabe und
  eigenen Sätzen beim Abruf, Standort und Art, Prüfung eines Systems überholt nur dessen Befunde,
  `fix` nur mit Befund. Vertrauensgrenzen am echten Wegwerf-sshd, je ein Test: neue Adresse (Gerät
  und fremdes Konto abgelehnt, falscher Benutzer: nichts übernommen, alter Zugang bleibt), neuer
  Schlüssel (vor dem Eintragen scheitert die Anmeldung, nichts übernommen; danach übernommen und der
  alte gelöscht), anderer Host-Schlüssel (ohne oder mit falschem Vergleich nichts übernommen,
  gesperrt nichts); Zertifikat neu festhalten nur mit verglichenem Fingerabdruck.
- `web/tests/infrastructure-system.browser.js`: Systemseite nach dem Entwurf (drei Zustände als
  Reiter, der dringendste zuerst, Pfeiltasten, Messwerte, Befunde mit „Plan ansehen …“ und
  „Beheben …“, Maßstab, Befunde ohne Zuordnung, Bausteine mit drei Zuständen, Speicher, Aufgaben,
  Letzte Änderungen, kein Zugang und kein „System entfernen“ auf der Seite), Plan mit
  „sichert/ändert/prüft“, Seite eines Bausteins (Sicherheit unbekannt mit „Als System erfassen …“,
  Sicherheit vom gleichnamigen System, gestoppt nicht gemessen), alle fünf Einstellungsbereiche mit
  ihren Abläufen, Web-System mit Zertifikat, altes System mit „Neu einrichten“, schmale Ansicht.
- `web/tests/infrastructure-design.browser.js`: feste Flächen beim Wechsel der Ansicht, in der Ansicht
  eines Systems und in den Dialogen, reiner Text, kein Bedienelement ohne Funktion, der Dialog
  „System hinzufügen“ in seinen Schritten (SSH mit eigenem und mit Gruppenschlüssel,
  Web-Schnittstelle mit vorhandenem Dienstzugang und mit Token samt Zielfreigabe durch den
  Verwalter, Web-Schnittstelle mit festgehaltenem Zertifikat, Quelle mit Einlesen, Netzsuche mit Liste zum Ankreuzen und Geräten nacheinander, MCP, nicht freigegebenes Ziel, verworfener Zugang, „Passt so“
  und „Später ansehen“), Bestand unter einer Quelle in Liste und Systemansicht, Bestand mit 136
  Teilen (Bereiche mit Zahl, Nachladen, Suche, „Nur Auffälliges“, Seite des Bausteins, alles als
  reiner Text), „Heute“ mit dem, was wartet und ansteht, „Braucht“ und „Wird gebraucht von“ mit Sprung zum Teil oder System, Fristen nach Datum mit
  Abgelaufenem und Nahem,
  Aufgabe ansehen,
  freigeben und zurücknehmen, Vorschau eines Vorschlags mit Ausführen und Ablehnen, Vorschau eines
  Plans mit allen Schritten, einer Erlaubnis und dem Ausgang je Schritt, Vorschau eines Laufs über zwei
  Systeme mit einer Erlaubnis für alle, Stufe,
  Not-Aus, Sperre, Entwerfen lassen, Aktionen (Betrieb in der Liste, Knöpfe an der Zeile je nach
  Betrieb, Ausführen-Dialog mit Zeile, Nachprüfung und Betroffenem, Ergebnis, „dein Klick“ im
  Verlauf, Not-Aus sperrt „Ausführen“, „nur lesen“ mit Grund, fehlende Aufgabe mit Entwerfen
  lassen; „Kann Lumen hier noch nicht“, Auswahl mehrerer Bausteine mit übersprungenem, Sicherungspunkt
  mit Namen, Zurücksetzen mit Sicherungspunkt vorher und Rückweg, Löschen mit eingetipptem Namen,
  Bereitstellen mit und ohne freigegebene Aufgabe), Aufgaben (eine je Aufgabesname, Systeme wählen, ausführen,
  neue Aufgabe für mehrere Systeme frei oder aus einer Vorlage, Zeitplan setzen, verschieben, wegnehmen, letzten Lauf ansehen), Prüfung, Frage, Themes, schmale Ansicht.
- Bekannte Grenze: Ein aktuelles `sshd` bremst eine Quelle, die sich oft verbindet, ohne sich
  anzumelden (`PerSourcePenalties`). Viele Nachsehen- und Schlüssel-Abfragen in kurzer Zeit gegen
  dasselbe System können deshalb vorübergehend „antwortet nicht“ ergeben.
- Nicht geprüft: eine Netzsuche in einem echten Netz (der Servertest fragt nur die eigene Adresse
  des Rechners), das Nachsehen gegen ein echtes Gerät und aus dem Cluster heraus, ein Lauf mit echtem Modell und echtem System (auch: ob das Modell brauchbare
  Aufgaben im verlangten Format entwirft), ein Netzgerät ohne POSIX-Shell, die Code-Laufzeit
  im Container. Wie die Engine eine Ablehnung dem Modell zeigt, ist nur am Protokoll belegt.
