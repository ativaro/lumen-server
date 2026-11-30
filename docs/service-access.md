# Dienstzugänge — Vertrag und Bedienung

Dies ist delegierter Serverzugriff, kein persönlicher Browser-Passworttresor.
Der Betreiber des Hosts kann serverseitig entschlüsselbare Dienstzugänge erreichen.
Die UI muss das bei der Freigabe klar benennen. Eigene eingeschränkte Diensttoken
verwenden. Niemals KDBX-Masterpasswörter oder Desktop-Tresore automatisch übernehmen.

Grenzen: Browser → authentifizierte API; verschlüsselte Datenbank → Broker;
MCP/Modell → erlaubte Operationsreferenz; Broker → ein ausdrücklich zugelassenes
HTTPS-Ziel. Benutzer- und interne Speicherzuordnung sind Teil des verschlüsselten Inhalts;
daraus entsteht keine globale Workspace-Auswahl.
Kein Secret-Feld im lesenden API-/MCP-Schema und keine Anfragekörper in Logs.

- Dienstursprünge werden unter Einstellungen → Dienstzugänge von einem Administrator freigegeben; alternativ am Host mit `LUMEN_SERVICE_ORIGINS`.
  In derselben Liste stehen die SSH-Ziele der App [Infrastruktur](infrastructure.md) als `ssh://adresse:port`; für sie gelten dieselben Adressregeln, sie geben keinen Dienstzugang frei.
  Requests akzeptieren nur HTTPS, keine URL-Zugangsdaten/Proxies/Cookies. Weiterleitungen folgt nur ein
  lesender Aufruf (GET/HEAD), höchstens drei und jede an denselben Ursprung (Schema, Host, Port).
  DNS wird pro Request geprüft; Loopback, Link-local, Multicast und nicht
  spezifizierte Ziele sind gesperrt. Verbindung geht an die geprüfte Adresse,
  TLS prüft weiterhin den ursprünglichen Hostnamen.
- Jede Operation hat einen festen HTTP-Pfad und Methode; keine freie URL oder
  frei vom Modell gesetzte Auth-Header. Generische Bearer-/API-Key-/ID+Secret-
  Header, kein BookStack-Sonderfall. Antworten auf 1 MiB und 15 Sekunden Lesezeit begrenzt; ein ändernder
  Aufruf nimmt nur JSON an. Antwortet ein lesender Aufruf nicht mit JSON (etwa mit einer Start- oder
  Anmeldeseite) oder mit einer Weiterleitung, der er nicht folgt, kommt sie als `{"page":{…}}` zurück:
  Medientyp, Kopfzeilen `Server`/`Location`, Titel, Generator und der Anfang des sichtbaren Texts ohne
  Skripte, als fremde Daten; eine längere Seite endet nach 1 MiB (`cut`). Bekannte
  Zugangswerte einschließlich verbreiteter Kodierungen werden vor Rückgabe geschwärzt.
  Das ist keine allgemeine Erkennung beliebiger Geheimnisse in fremden Inhalten;
  erlaube nur vertrauenswürdige, dafür geeignete Dienstendpunkte.
- Standard: nach API-Neustart gesperrt; Freigabe im RAM für 15 Minuten.
  Dauerhafter Always-on-Zugriff ist ein ausdrücklicher, verschlüsselt gespeicherter
  Opt-in pro Dienst. Widerruf und Versionswechsel werden vor jedem Request geprüft.
- GET darf nach Dienstfreigabe lesen. Änderungen erzeugen eine unveränderliche
  Vorschau und benötigen Browserbestätigung. Höchstens eine Ausführung;
  unklare Transportabbrüche werden als unklar markiert und niemals automatisch
  erneut gesendet. Keine Erfolgsmeldung allein aufgrund eines gestarteten Requests.
- Geräte erhalten eine eigene, standardmäßig ausgeschaltete Fähigkeit
  „Dienstzugänge“. Bestehende Verbindungen bekommen sie nicht automatisch.

Abnahmefälle vor Nutzung echter Token: fremder Benutzer/fremdes Projekt, geänderte
Revision, Widerruf, Neustart/Unlock, konkurrierende Bestätigung, Redirect,
DNS-Rebinding/Metadatenziel, ungültiges Zertifikat, Secret-Echo, Größenlimit und
Transportabbruch. Tests verwenden nur synthetische Zugangswerte und lokale
kontrollierte HTTPS-Fixtures.

## Bedienung und Grenzen

Einstellungen → Dienstzugänge → Dienst verbinden. Erst das genaue HTTPS-Ziel,
dann Bearer, API-Key oder Token-ID/Secret und feste Operationen wählen. Ohne
Always-on-Auswahl gilt die Freigabe 15 Minuten; nach API-Neustart ist sie gesperrt.
Schreibanfragen erscheinen unter „Anfragen und Freigaben“ mit Ziel und Inhalt.
HTTP 202 bedeutet nur „vom Dienst angenommen“, nicht den Abschluss der externen Arbeit.
Geräte-MCP benötigt zusätzlich die neue Fähigkeit `services`; ältere Geräte
bekommen sie nicht automatisch. `lumen_service_catalogue` und `lumen_service_call`
enthalten keine Authentifizierungsargumente und können keine Schreibfreigabe erteilen.

Der dedizierte Fernet-Schlüssel liegt mit Modus 0600 unter `/service-keys/key`
im eigenen Compose-Volume. Die Engine-Sandbox erhält darauf keinen Dateizugriff.
Das normale App-/Desktop-Backup-Volume enthält diesen Schlüssel nicht. Nur die
operatorgeführte verschlüsselte **Gesamtsicherung** nimmt das Schlüsselvolume
separat auf; es muss beim Totalverlust gemeinsam mit der Datenbank wiederhergestellt
werden. Ohne den passenden Schlüssel werden gespeicherte Zugänge gesperrt statt
mit einer falschen Zuordnung weiterzuarbeiten. Alte Recovery-Pakete vor dieser
Funktion bleiben wiederherstellbar und enthalten noch keine Dienstzugänge.

Geprüft: Besitzerbindung, Revision, Neustart, ausdrücklicher Always-on-Zugriff,
Schlüsselverlust/-Restore, verschlüsselte Zuordnung, parallele Freigaben,
Widerruf pro Gerät, echte TLS-Verifikation, Redirect-Abwehr, Secret-Echo,
Antwortgröße und langsame Übertragung. Nur synthetische Testzugänge verwendet.
Webformular/Schreibvorschau/HTTP-202-Anzeige auf Deutsch und Englisch bei
390/768/1440 px geprüft. Backend-Validierungsfehler spiegeln keine Formulardaten.

Die App [Infrastruktur](infrastructure.md) benutzt einen Dienstzugang für Systeme mit
Web-Schnittstelle: Ihr Auftrag sendet über denselben Sender nur `GET` und `HEAD` mit Pfaden, die
wörtlich in einer vom Besitzer freigegebenen Anleitung stehen, statt der festen Vorgänge des
Dienstzugangs; nur mit „Auch nach Serverneustart automatisch nutzen dürfen“.

Web und freigegebenes Desktop-MCP können ausdrücklich gewählte Dienste an
Serveraufträge übergeben. Routinen verwenden ausschließlich lesende Aktionen
ihrer ausgewählten Dienstquellen. IMAP/SMTP/CalDAV sind eigene Protokolle und werden nicht als
beliebige HTTP-Operationen ausgegeben. Der inzwischen vorhandene persönliche [Browser-Tresor](vault-web.md) und
[delegierte Vault-MCP-Zugriffe](vault-mcp-sessions.md) haben eigene Freigabe- und
Schlüsselverträge; sie werden nicht automatisch als gespeicherter Dienstzugang übernommen.

## Begrenzte Serveraufträge und Routinen

Ein Auftrag erhält höchstens fünf ausdrücklich ausgewählte Dienstreferenzen samt
Revision. Nur Always-on-freigegebene Zugänge sind im separaten Worker verwendbar.
Das Modell wählt über ein begrenztes JSON-Protokoll eine feste Aktion oder eine
Antwort; maximal sechs Dienstanfragen pro Auftrag. Es erhält weder Schlüssel noch
freie Netzwerk-/Dateiwerkzeuge. Geänderte oder widerrufene Zugänge stoppen den Lauf.
Eine Schreibanfrage versetzt den Auftrag in „Wartet auf Freigabe“. Browserfreigabe
prüft zusätzlich Auftrag, Generation und Abbruch; Ausführungsergebnis und erneute
Queue-Zustellung werden zusammen committet. Unklar bleibt unklar und löst niemals
selbstständig eine Wiederholung der externen Änderung aus.

Modellentscheidungen werden strukturell validiert, nicht anhand sprachabhängiger
Wortfilter. Einmal abgelehnte/ausgeführte/unklare gleiche Änderungen werden innerhalb
desselben Auftrags auch dann blockiert, wenn das Modell sie erneut vorschlägt.
Dienstaufträge bleiben auf dem Server; fertige Ergebnisse lassen sich separat teilen.
Lesende Routinen verwenden dasselbe begrenzte Werkzeugprotokoll und die vorhandenen
stabilen Befundschlüssel. Änderungen pausieren Routinen und benötigen eine erneute
Aktivierung. Proaktive Dienste sind nicht automatisch für andere Aufgaben freigegeben.

Backend-Abnahme verwendet kontrollierte Modellantworten und echte PostgreSQL-
Transaktionen. Erfolgreiche Live-Inferenz ist weiterhin vom funktionsfähigen
Anbieterzugang abhängig; diese Grenze wird durch die Werkzeugtests nicht aufgehoben.

## Eigene Modellanbieter

Unter Einstellungen → KI-Anbindung → Erweitert können Administratoren eine eigene
HTTPS-Anbieteradresse erlauben oder wieder sperren. Dafür wird ausschließlich der
Origin übertragen, kein API-Schlüssel. Anbieter- und Dienstfreigaben sind getrennt;
das Erlauben einer API macht sie nicht automatisch zum Modellanbieter. Sperren
verhindert neue Engine-Anfragen und bricht laufende Anfragen beim nächsten
Statusabruf ab. Bereits an den Anbieter gesendete Inhalte lassen sich nicht
zurückholen. Hostseitig gesetzte `LUMEN_PROVIDER_ORIGINS` bleiben dort verwaltet.
Beim Wechsel der Adresse leert das Formular neu eingegebene Zugangsdaten.

## Reale Modellprüfung

Die Dienstentscheidung verwendet ein Schema mit vollständigen Alternativen je
freigegebener Operation. Eine Leseoperation nimmt nur einen leeren Body an;
Dienst-ID und Operation sind gebunden. Antwortvarianten benötigen echten Text.
Der Broker prüft diese Grenzen unabhängig erneut. Der normale Hinweis auf fehlende
Schreibwerkzeuge wird durch eine passende Beschreibung des vermittelten
Freigabeablaufs ersetzt. Die Engine selbst erhält weiterhin keine externen Tools.

Mit einem künstlichen privaten HTTPS-Dienst und Qwen3-4B geprüft: Leseauftrag,
separater Änderungsauftrag, unveränderte Vorschau bis zur Freigabe, genau ein PATCH,
anschließende Modellantwort und Redaktion eines vom Testdienst zurückgespiegelten
Testtokens. Keine produktiven Konten oder Dienstinhalte verwendet.
Das Modell ist keine Garantie für korrekte Aufgabenerledigung: die kleinere
1.7B-Fixture lieferte fehlerhafte Entscheidungen; auch 4B ließ in einer kombinierten
Lese-/Änderungsfrage die Änderung aus. Dienstverlauf und Vorschau bleiben die
prüfbare Quelle dafür, was tatsächlich ausgeführt wurde. Keine Behauptung, dass
beliebige natürliche Aufträge mit jedem Anbieter zuverlässig funktionieren.
