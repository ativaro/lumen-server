# Persönliche Remote-MCP-Verbindungen

Der gewöhnliche Lumen-Auftrag kann die vorhandenen OpenCode-MCP-Werkzeuge eines
bewusst verbundenen Dienstes verwenden. Die Werkzeugnamen, Beschreibungen und
Schemas stammen vom Dienst. Es gibt keinen Home-Assistant-Sonderweg.

Unter Einstellungen → Dienstzugänge → Remote-MCP-Verbindungen richtet der
Benutzer Endpunkt und optionale Authentifizierungsheader ein. Die Verbindung
ist persönlich; sie erlaubt dauerhaft alle veröffentlichten Werkzeuge für die
eigenen Aufträge, einschließlich angeforderter Änderungen. Dies ist eine
bewusste Dienstfreigabe, keine zusätzliche Einzelabfrage vor jedem Werkzeug.
Widerrufen oder Deaktivieren verhindert neue Aufgaben und weitere
Ergebnisannahme; bereits begonnene externe Aktionen werden nicht rückgängig.

Endpunktpfade, Query und Header bleiben mit dem bestehenden Dienstschlüssel
verschlüsselt. Die API gibt nur Ursprung, Namen, Revision und Status zurück;
auch die Bearbeitung liest Secrets nicht zurück. Die Serververwaltung kann
Dienstzugänge entschlüsseln. Ein eingeschränktes Dienstkonto ist angemessen.

`server/remote_mcp.py` verwendet die vorhandene Dienstablage und RLS. Die echte
laufende Aufgabe, Generation, persönliche Zuordnung, Geräteberechtigungen,
Revision und Zielzulassung werden vor Start und während der Ausführung geprüft.
Projektgespräche erhalten nur ausdrücklich unter **Projektfreigaben** ausgewählte
Verbindungen. Die Freigabe gilt pro Verbindung und Projekt ausschließlich für
die eigenen Gespräche; andere Projektmitglieder erben keinen Dienstzugang.
Aktuelle Bearbeitungsrechte, ein aktives Projekt und bei Geräten zusätzlich
`projects` werden vor und während der Ausführung geprüft. Eine Änderung der
Projektfreigaben erhöht die Verbindungsrevision und beendet laufenden Zugriff.
Bei Vault-Verbindungen ist danach eine neue Sitzungsfreigabe erforderlich;
erneute Freigaben erhalten die ausgewählten Projekte. Die IDs stehen in der
vorhandenen verschlüsselten Verbindungskonfiguration, ohne neue Datenmigration.
Code-Aufgaben, Lernläufe und Routinen bekommen diese privaten Verbindungen
weiterhin nicht. `server/native_tools.py` bindet die geprüfte Konfiguration;
`server/engine.py` übergibt sie an den normalen OpenCode-MCP-Client. Seine
Alias-Werkzeuge sind gezielt erlaubt, eingebaute Shell-/Dateiwerkzeuge bleiben
gesperrt. `lumen-service-access` befähigt das Modell zu Ermittlung, Aktion und
Ergebnisprüfung, statt einen Ablauf vorzugeben.

Die administrative Ursprungsliste ist eine Einrichtungs- und Vertrauensgrenze.
Sie behauptet keinen IP-gepinnten HTTP-Proxy: Landlock begrenzt TCP-Ports,
nicht Zieladressen. Der freigegebene MCP-Dienst selbst muss vertrauenswürdig
sein. HTTP erfordert ausdrückliche Einwilligung; es verschlüsselt Inhalte nicht.
SDK 1.32.0 verhindert die bekannte Weitergabe von Headern/Sitzungen/Inhalten
an fremde Redirect-Ursprünge. OpenCode behält seinen üblichen Transport.

Unterstützt sind Remote-MCP-Endpunkte ohne interaktiven OAuth-Flow. Lokale
MCP-Kommandos werden nicht gestartet. Maximal 16 aktive Verbindungen und 50
Dienstzugänge; unveränderte Bearbeitung lässt geheime Werte durch Auslassen
bestehen. Bestehende HTTP-Dienste und Vault-Freigaben bleiben eigene Routen.
Es ist keine allgemeine Zusage, dass sämtliche Desktop-Systemwerkzeuge oder
jede Routine nun auf dem Server verfügbar sind.

Der Engine-Build ist unter `deploy/engine/build-engine.py` mit dem vollständigen
Quellpatch und gepinnten Eingaben hinterlegt; `deploy/Dockerfile` baut ihn in
einer eigenen Stufe. Die qualifizierte Zielplattform ist Linux x64. Für ein
Release werden der gemessene Binärhash und die Sicherheits-/Kompatibilitäts-
proben des konkreten Artefakts zusätzlich geprüft.
