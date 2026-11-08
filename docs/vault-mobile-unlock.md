# Lumen Vault: mobile Freigabe

Der persönliche Server-Tresor kann zusätzlich über ein verbundenes iPhone geöffnet werden. Masterpassphrase, Schlüsseldatei und vorhandener Passkey bleiben direkt verwendbar. Gemeinsame Tresore sind nicht Teil dieser Freigabe.

Im Browser oder eingebetteten Desktop-Vault „Mit Lumen Mobile entsperren“ wählen. In Lumen Mobile die Entsperranfrage öffnen, anfragenden Client und sechsstellige Prüfnummer vergleichen und ausdrücklich freigeben. Eine eingerichtete Geräteentsperrung fordert auch bei bereits offenem iPhone-Vault erneut Face ID/Touch ID an. Ohne Geräteentsperrung zunächst lokal die Masterpassphrase verwenden. Der vollständige persönliche Tresor wird auf dem anfragenden Client geöffnet; dies ist weitergehender als eine einzelne Werkzeugaktion. Eine Werkzeugaktion braucht weiterhin ihre eigene konkrete Bestätigung.

Nur dieselbe Kontobindung mit aktiver mobiler Vault-Freigabe darf bestätigen. Die zwei Minuten gültige Anfrage bindet die exakte anfragende Sitzung, Geräteberechtigung, aktuelle Tresorfassung und einen neuen RSA-OAEP3072/SHA256-Schlüssel. Der private RSA-Schlüssel ist nicht exportierbar und lebt nur in der anfragenden Ansicht. Das iPhone prüft die Entschlüsselung der angefragten Fassung lokal und verschlüsselt das Schlüsselmaterial für diesen Empfänger. Ein Serverzufallswert fließt in Prüfnummer und OAEP-Kontext ein. Der Server vermittelt nur Chiffretext; Ablauf, Widerruf, Fassungstausch, Abbruch und einmalige Abholung werden geprüft. Beim Verlassen der anfragenden Seite wird der private Schlüssel verworfen. Das bestehende Vertrauensmodell für vom Server ausgelieferten Browsercode gilt weiter; dies ist kein Schutz gegen bösartig ausgetauschten Same-Origin-Code.

Die offene Mobile-App lädt wartende Anfragen nach. Optionales APNs-Opt-in sendet ausschließlich einen generischen Hinweis und die Anfragekennung; Tippen lädt frische authentifizierte Anfragen und genehmigt nichts. APNs-Zustellung ist ein Hinweis, keine Voraussetzung für Masterpassphrase, Passkey oder Vordergrundfreigabe. Native Face-ID-Entsperrung bleibt lokal in der geschützten, nicht synchronisierenden Keychain.

## Optionaler Push-Betrieb

Server: `LUMEN_APNS_KEY_FILE` (absoluter, eigentümergeschützter P256-PEM-Schlüssel), `LUMEN_APNS_TEAM_ID`, `LUMEN_APNS_KEY_ID`, `LUMEN_APNS_TOPIC`, `LUMEN_APNS_ENVIRONMENT` (`production` für TestFlight, `sandbox` für Entwicklung). Schlüssel nur als geschütztes Secret-Mount bereitstellen, nie im Repository. Getrennte Apple-APNs-Schlüssel auf Lumen Mobile und jeweilige Umgebung beschränken. Die signierte App benötigt das passende `aps-environment`-Entitlement und ein aktualisiertes Provisionierungsprofil. Das ist unabhängig vom App-Store-Connect-Release-Schlüssel.

Das iPhone benötigt `vault_sync` und für Push zusätzlich `notifications`. Aktivieren/Deaktivieren sind explizit. Geräte-Push-Token werden verschlüsselt, sitzungs- und berechtigungsgebunden gespeichert. Registrierungen verwenden einen Revisionsvergleich; Abschalten erhöht die Revision und verhindert verspätetes erneutes Aktivieren durch eine ältere Anfrage. Einmal abgelaufene oder widerrufene Freigaben werden nicht automatisch erneuert. Providerfehler enthalten keine Geräte- oder Signiertokens im Log.

## Prüfung

`npm run test:vault`, `npm run build`; API-Tests `test_vault_remote_unlock.py`, `test_rust_mobile_push.py` plus bestehende Vault-/Gerätefälle. Reproduzierbare Browserabnahme: `npm --prefix web exec -- vite --config tests/vault-remote.vite.ts`, danach `web/tests/vault-remote.browser.js` über Playwright CLI ausführen (`ARTIFACT_ROOT` durch den lokalen Ausgabepfad ersetzen). Sie verwendet echte Vault-/RSA-Bausteine und synthetisches Netz/Keychain, keinen echten Face-ID-Sensor. iOS-SDK-/Simulatorprüfung und reale APNs-Zustellung sind getrennte Abnahmeschritte.

Apple-Primärquellen: [APNs-Verbindung und Signiertoken](https://developer.apple.com/documentation/usernotifications/establishing-a-token-based-connection-to-apns), [Push-Anfragen](https://developer.apple.com/documentation/usernotifications/sending-notification-requests-to-apns), [APNs-Registrierung](https://developer.apple.com/documentation/usernotifications/registering-your-app-with-apns).

## Einzelne Werkzeuganfragen

Eine `vault_use_requests`-Anfrage ist keine vollständige Entsperranfrage für einen
anderen Client. Lumen Mobile lädt beide Arten getrennt nach. Der Hinweis „Zugriff
prüfen“ öffnet ausschließlich die aktuell autorisierte Werkzeuganfrage über
`mobile-vault.html?vault_request=<UUID>`. Die Webansicht prüft Eigentümer,
Tresorbereich, Mitgliedschaft und aktuelle Fassung. Geteilte Tresore können hier
mit ihren bestehenden Rechten lokal per Passphrase geöffnet werden; die native
Geräteentsperrung bleibt auf den persönlichen Tresor beschränkt. Ohne Kennung
bleibt die normale mobile Tresoransicht erhalten.

Ein noch nicht zugelassenes Dienstziel bleibt als prüfbare Anfrage sichtbar.
Es findet weder ein Netzaufruf noch eine Entschlüsselung statt. Nur eine vollständige
Browser-Administrationssitzung kann das genaue Ziel ausdrücklich dauerhaft zulassen;
HTTP benötigt dabei eine Risikobestätigung. Gekoppelte Desktop-/Mobile-Sitzungen
erhalten keine Administrationsrechte. Danach bleiben lokale Passphrase, Passkey
oder eingerichtete Geräteentsperrung und die konkrete einmalige Aktionsfreigabe
getrennte Schritte. Unmittelbar vor Schlüsselzugriff und Ausführung wird der
aktuelle Antrag erneut geprüft. Ablehnen ist auch bei blockiertem Ziel möglich.

Neue Werkzeug- und Entsperranfragen wecken nach Datenbank-Commit den nativen
API-Sender. Er fasst Wecksignale zusammen und liest fällige Anfragen in begrenzten
Seiten aus der Datenbank. Ein Advisory-Leader verhindert doppelte lokale
Zusteller. Nur der native API-Dienst erhält den APNs-Schlüssel; Worker erhalten ihn
nicht. Der mobile Push enthält einen generischen Hinweis und
`lumen_vault_use_request`, niemals Dienstnamen oder Secrets. Er genehmigt nichts.
Abgelaufene, entzogene oder veraltete Anfragen werden vor Zustellung erneut geprüft.
Nach einem Neustart liest der Sender noch gültige Anfragen erneut; ein Hinweis
kann mehrfach ankommen. Ein beendeter oder abgelaufener Antrag wird dadurch nicht
erneut freigegeben. Die authentifizierte Vordergrundabfrage bleibt maßgeblich.
Nach Freigabe kann Lumen das tatsächliche
Ergebnis mit dem Statuswerkzeug lesen; eine allgemeine automatische Fortsetzung
alter Aufträge wird damit nicht behauptet.
