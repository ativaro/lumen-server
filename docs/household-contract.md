# Haushalt im Web

Geräte, Verträge und eigene Ereignisse des Kontos, ohne Projekt- oder Bereichsauswahl.
Strukturierte Felder: Titel, Anbieter, Referenz/Seriennummer, Beginn, Frist,
Erinnerungsvorlauf, Notizen und ausgewählte unveränderliche Files-Versionen.
Kein automatisches Einlesen privater Dateien oder Nachrichten. Ein Eintrag ist
keine Kündigung, Zahlung oder Kalenderfreigabe.

Bestehende Ressourcenrechte/RLS, Revisionsprüfung beim Bearbeiten/Archivieren,
ID-basierte wiederholbare Anlage. Neue Einträge entstehen persönlich; vorhandene
IDs behalten ihre historische ACL-Zuordnung. Das bestehende Limit von 500 aktiven
Einträgen je interner Speicherbindung bleibt erhalten.
Archivieren behält Belege und Daten. MCP liest und schreibt nur
mit einer ausdrücklich freigegebenen separaten Haushalt-Fähigkeit; für neue
Dateiverknüpfungen ist zusätzlich Artefaktrecht nötig. Keine direkte
Löschung über das Modell. Sichtbare Quellenlinks folgen denselben Dateirechten.

Fristen erscheinen in der App mit Datum und Vorlauf. Optional richtet der Nutzer
über die vorhandenen Routinen einen täglichen Fristencheck ein: eigene Zeitzone,
die Ruhezeit, Pause und Zustellung über den bestehenden Meldungsweg. Keine still
aktivierten Erinnerungen, keine automatische Mail. Ein Prüflauf ist ein
gewöhnlicher Routinenlauf: Er sieht, was die Läufe davor geantwortet haben
(`lumen_routine_history`), und meldet eine Frist nur, wenn sie neu ist
(`lumen_notification_send`); der Server vergleicht keine Antworten. Ausgewählte
Fristen gelten als Daten und benötigen keine Sprach-/Schlüsselworterkennung.

Abnahme: UI/API/MCP durchgehend; Leser/Fremdnutzer, Gerätewiderruf, fremde Belege,
konkurrierende Änderung, Datum und wiederholter Prüflauf, leeres Ergebnis, Archiv,
DE/EN sowie 390/768/1440 px. Keine persönlichen Vertragsdaten für die Abnahme.

Bei geteilten Gesprächsergebnissen werden nicht passende private Einträge und
Belegmetadaten vor Pagination ausgeschlossen; ein privater Treffer blockiert
nicht die gesamte zulässige Liste. Die Web-App bleibt kontoweit. Siehe
[Account-Vertrag und technische Übergänge](account-resources.md).
