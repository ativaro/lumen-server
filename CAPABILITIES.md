# Capability status — 0.1

| Capability | Current implementation |
|---|---|
| Web shell / responsive Home | Petrol dashboard matching approved design, top navigation, local fonts/artwork, real task/device/backup status and Linux host CPU/RAM; no demo data |
| Multiuser | Personal accounts, explicit resource permissions and independent project memberships, PostgreSQL RLS |
| Login | Passphrases, optional TOTP, recovery codes; passkeys/SSO pending |
| Lumen Notes | Collections from synchronized folders, empty collections, revision-checked note moves and opt-in AI permission per note enforced across tasks, routines and handoffs. Markdown synchronization with native Lumen Notes, conflict copies and tombstones; separate confirmed memories. See [Notes](docs/wissen.md). |
| Lumen Drive | Explicit versioned upload / restore / image preview / download / search; read-only administrator-approved server/NAS mounts with visible provenance |
| Conversations | Five recent threads with pagination, bounded follow-up context and safe Markdown tables |
| Persistent harness | PostgreSQL queue, separate worker, cancellation, recovery status, idempotent submission |
| Engine | Pinned OpenCode, isolated profiles; real local inference, SSE and abort verified. Anonymous free-provider access rejected; no production provider configured by this test |
| Routines | Interval / cron / document/file events; quiet hours, 24 automatic runs/user/day, unchanged-result suppression; repeated real model evaluation and one-notification semantics verified |
| Desktop bridge | Native browser-initiated pairing with local consent and user background service; outbound HTTPS, private memory mirror, notifications, pending handoffs. Confirmed memory is a separate native assistant source; consented artifact return and native Vault destination available |
| Notifications | Shared private read/archive/snooze state and reminders through Web, bridge, MCP and server assistant; revision checks and device rights retained. Native desktop additionally exposes popup/game-quiet preferences. [Details](docs/notifications.md) |
| MCP | Actual Streamable HTTP SDK transport and device-bound tools; generalized OAuth pending |
| Backup destination | Paired server selectable in native Vault wizard; real encrypted restic backup/check/restore and append-only repository; separate keys; one-hour read-only recovery grants to another paired desktop |
| Vault synchronization | Explicit native publication/adoption of encrypted KDBX versions, default-off device permission, CAS conflicts retained, verified local restore and persistent displaced ciphertext. Manual whole-version selection or local conservative entry union with preserved conflict copies/history and new folder hierarchies; background ciphertext sync is opt-in. Browser personal/shared vaults add local decryption, conservative automatic merge on publish, role-based sharing and passkey unlock; see docs/vault-web.md. Existing native prerelease boundaries remain |
| Assistant tools | Typed server-native app tools for new interactive conversations: scoped reads, reviewable note/memory/mail/calendar proposals, paused routines, project drafts, authorized device diagnostics/Wake-on-LAN and live Open-Meteo weather with place lookup, local data time and attribution. Durable receipts, current device capabilities and consent checks; no shell or arbitrary host/network access. [Tool contract](docs/assistant-tools.md) |
| Delegated service access | Separate encrypted key volume, fixed approved HTTPS operations, session/always-on unlock, immutable browser write approval and explicit device MCP capability; bounded service-scoped task loop with write approval/resume and read-only routine sources; real model reads and human-approved writes over TLS, resume and secret redaction qualified with isolated Qwen3-4B fixture; model accuracy remains provider-dependent |
| Projects / Translate | Independent project collections with explicit resource references, versioned planning, and durable text translation, rewriting and correction through Web/API/MCP; PDF layout translation and other app ports remain open |
| Reader | PDF.js browser rendering, page/zoom controls and version-specific saved excerpts; original PDF unchanged; OCR/layout translation remain open |
| Inbox | Private IMAP/SMTP accounts, bounded text reading and immutable browser-approved drafts; separate opt-in MCP permission. Selectable IMAP folders and explicit bounded attachment downloads; CalDAV discovery, bounded occurrence listing and immutable browser-approved event creation/editing available |
| Meeting / Radio | Shared app, explicit browser recording/upload/playback, bounded offline CPU transcription, real-model meeting summaries and radio scripts; ephemeral dictation in the shared composer; optional local native WAV synthesis; opt-in conversational loop with silence detection, visible listening/thinking/speaking states, interrupt/end and preserved follow-up context |
| Household | Account records with original resource ACLs, versioned receipt links, revisions/archive and explicit timezone-aware deadline routines; separate opt-in MCP permission |
| Companion / System | Explicit native launch confirmation; consented one-time CPU/RAM/disk/network snapshot shown in Web/API/device-bound MCP. No process/window capture or implicit remote modification |
| Language | German / English UI with draft-preserving switch; generated content follows the selected model and task |
| Server recovery | Consistent encrypted Restic package and empty-destination restore, verified across two fresh VMs including native KDBX restore |

The comprehensive [plan](tasks/plan.md) remains the target. This file describes verified delivery and limits, not a change of the user's intended destination.

Implementation decision: direct Psycopg plus ordered SQL migrations is sufficient for this schema. PostgreSQL is also the durable job store via Procrastinate; no Redis dependency is introduced. Service failures are correlated using task/request IDs. No production data or credentials are part of this repository.

### Native Servergespräche (erster Anschluss, 06.10.2026)

Lumen Desktop/Files/Search können Textgespräche ausdrücklich über den gekoppelten
Server ausführen. Bridge-Verlauf, Quittungssuche nach unklarer Übermittlung,
Folgeaufträge und Abbruch nutzen vorhandene private Serveraufträge. Der Client
speichert zusätzliche UUID-Quittungen, keine Providerzugänge. Standard lokal;
kein automatischer Fallback. Begrenzungen und Tests:
[Plattformvertrag](docs/server-desktop-platform.md#gelieferter-erster-inferenz-schritt--06102026).

### Persönlicher Notizabgleich (06.10.2026)

Im Server unter **Geräte** die Fähigkeit **Notizen synchronisieren** freigeben;
in **Lumen Wissen → Einstellungen → Serverabgleich …** den persönlichen Ordner
ausdrücklich aktivieren. Hintergrundabgleich auch bei geschlossenem Wissen über den Verbindungsdienst
nach ausdrücklicher Aktivierung; zusätzlich manuell im Dialog. Offline-/Webänderungen, Konflikte, Löschungen,
verlorene Bestätigungen und Rechteentzug sind geprüft; zusätzlich zwei isolierte
installierte Desktop-Clients gegen den laufenden HTTPS-Server.
Textnotizen mit Ordnern, optionalen verknüpften Anhängen und gemeinsamen Bereichen.
Keine Ende-zu-Ende-Verschlüsselung oder Tresorsynchronisation durch diesen Anschluss. [Vertrag und Grenzen](docs/note-sync.md).

### Verschlüsselter Vault-Hintergrundtransport · 06.10.2026

Geliefert: explizit aktivierbarer Versand lokaler KDBX-Änderungen und Empfang neuer
Serverfassungen durch den vorhandenen Desktop-Verbindungsdienst, unabhängig von
Vault-Fenster und Entsperrstatus. Private dauerhafte Quittungen, erwarteter Serverkopf,
Konflikterhalt und Kontobindung; Empfang ersetzt keine aktive Datei. Native Prüfung,
Übernahme und Zusammenführen bleiben lokal nach Entsperren. Gemeinsame Tresore sind separat im Browser verfügbar; widersprüchliche Werte bleiben dort als Konfliktkopien erhalten. Der native Hintergrundtransport entschlüsselt oder übernimmt keine Einträge. Details: [Vertrag](docs/vault-sync.md).

### Mehrgeräte-Diagnose · 06.10.2026

Geräteübersicht: eigene Desktops bewusst auswählen, feste Statusanfrage, Ergebnis
pro Gerät, fünf Minuten Ablaufzeit, idempotente Übermittlung und gezielte
Wiederholung nur fehlgeschlagener/abgelaufener Ziele. Native Vorschau/Freigabe bleibt.
Zusätzlich: gespeicherte Gruppen, Versionsmeldungen, ausdrücklich delegierte
Geräterechte, feste Dienst-/Update-Aktionen und Zeitpläne. Keine beliebigen
Shellbefehle. [Diagnose](docs/device-diagnostics.md), [Verwaltung](docs/device-management.md).

### Wake-on-LAN über ein eigenes sendendes Gerät · 06.10.2026

Geräte → Wake-on-LAN einrichten → Gerät aufwecken. Standardmäßig ausgeschaltete
Senderfähigkeit `wake`, feste Magic Packets nur in direkt angeschlossene Netze,
Eigentümer-/Rechteprüfung, Quittungen und getrennte Anzeige von Versand und
Wiederverbindung. VPS benötigt keinen direkten LAN-Zugriff. Kein PXE oder harter
Neustart. [Einrichtung, Vertrag und Tests](docs/wake-on-lan.md).

### Native Gespräche, Vault-Vorschau und Hostbetrieb · 06.10.2026

Native Servergespräche: weitere Gesprächsseiten/ältere Nachrichten, explizite
UTF-8-Dateiübergabe bis 60 KB, Modell pro Auftrag und konkrete serverseitige
Freigaben. Zwei installierte Profile mit echtem Modell/TLS geprüft.
Vault: lokale Änderungsvorschau zählt neue Einträge und Konflikte ohne Mutation.
[Host-Assistent](docs/host-console.md): grafischer Backup-/Restore-/Update-Ablauf
mit optionalem signierten privaten Release-Kanal. Veröffentlichungsziel und
produktiver Vertrauensschlüssel sind noch offen.

## Desktop sync additions (7 October 2026)

Opt-in notebook collection sync, paired project metadata sync and selective native
Lumen Drive folders are implemented. Drive reuses `/api/files`, version families,
resource rights, storage budgets and opt-in encryption. No desktop execution,
private local paths or credentials are replicated. See [scope and verification](docs/drive-sync.md).
