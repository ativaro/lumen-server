import { SyncedPreferences } from "./sync-preferences";
import { MobileLogin } from "./mobile-login";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  Search,
  X,
  Settings,
  Brain,
  Sparkles,
  ShieldCheck,
  Bell,
  Link,
  HardDrive,
  Users,
  Grid2X2,
  ChevronRight,
  ArrowUpRight,
  Monitor,
  CalendarClock,
} from "lucide-react";
import { type Profile, type Space } from "./api";
import { tr, LanguageSwitch } from "./i18n";
import { ProviderSetup } from "./provider-setup";
import { PersonaSettings } from "./persona";
import { MemoryPreferences } from "./memory-preferences";
import { MemorySearchStatus } from "./memory-search";
import { ConnectedPermissions } from "./connected-permissions";
import { StorageSettings, StorageUsage } from "./storage";
import { Services } from "./services";
import { AccountSecurity, WorkspaceSettings } from "./settings-existing";
import "./settings.css";
import PhotoSettings from "./photo-settings";

type Scope = "personal" | "workspace" | "server";
type Props = {
  profile: Profile;
  space: Space;
  reload: () => Promise<void>;
  action: (fn: () => Promise<unknown>) => Promise<void>;
  spacesOnly: boolean;
  onDirty: (dirty: boolean) => void;
  navigate: (page: string) => void;
};
const scopes: Record<Scope, string> = {
  personal: "Persönlich",
  workspace: "Projekt",
  server: "Server",
};
const sections = [
  { id: "photos", scope: "workspace", title: "Photos", description: "Fotobibliothek aktivieren und ihr Verzeichnis festlegen.", icon: Grid2X2, keywords: "Fotos Photos Verzeichnis Ordner Bibliothek Speicherziel" },
  {
    id: "general",
    scope: "personal",
    title: "Allgemein",
    description: "Dein Konto und die Sprache der Oberfläche.",
    icon: Settings,
    keywords: "Sprache Deutsch English Konto Profil Darstellung Graphit",
  },
  {
    id: "memory",
    scope: "personal",
    title: "Gedächtnis & Lernen",
    description: "Du bestimmst, was Lumen behalten und wiederverwenden darf.",
    icon: Brain,
    keywords: "Erinnerungen Lernen Lösungen automatische Übernahme Gedächtnis",
  },
  {
    id: "persona",
    scope: "personal",
    title: "Persona",
    description: "Wie Lumen mit dir spricht und zusammenarbeitet.",
    icon: Sparkles,
    keywords: "Persönlichkeit Antwortlänge Anrede Ton Name Begleiter Lotse",
  },
  {
    id: "security",
    scope: "personal",
    title: "Sicherheit",
    description: "Schütze die Anmeldung bei deinem Konto.",
    icon: ShieldCheck,
    keywords:
      "Passwort Anmeldung Authenticator TOTP 2FA Wiederherstellung Codes iPhone Mobile QR",
  },
  {
    id: "notifications",
    scope: "personal",
    title: "Benachrichtigungen",
    description: "Meldungen, Erinnerungen und ruhige Zeiten.",
    icon: Bell,
    keywords: "Notification Meldungen Ruhezeiten Kanäle Hinweise Erinnerungen",
  },
  {
    id: "connections",
    scope: "personal",
    title: "Dienstzugänge",
    description: "Geschützte Verbindungen zu deinen Diensten.",
    icon: Link,
    keywords: "API Token Zugang Secret MCP Dienste BookStack Verbindung",
  },
  {
    id: "provider",
    scope: "workspace",
    title: "KI & Modelle",
    description: "Dein Anbieter und das Modell für dieses Projekt.",
    icon: Sparkles,
    keywords: "OpenCode Ollama Zen API Key Inferenz Provider Modelle Engine",
  },
  {
    id: "permissions",
    scope: "workspace",
    title: "Notes & Freigaben",
    description: "Welche Sammlungen Lumen lesen und bearbeiten darf.",
    icon: ShieldCheck,
    keywords:
      "Notizen Sammlungen automatisch ändern Kontext Berechtigungen Notes KI",
  },
  {
    id: "devices",
    scope: "workspace",
    title: "Geräte & Abgleich",
    description: "Verbundene Desktops und ihre Fähigkeiten verwalten.",
    icon: Monitor,
    keywords:
      "Synchronisieren Sync Drive Notizen Tresor Desktop Pairing Wake LAN",
  },
  {
    id: "automation",
    scope: "workspace",
    title: "Automationen",
    description:
      "Zeitpläne, Heartbeats und Freigaben für wiederkehrende Arbeit.",
    icon: CalendarClock,
    keywords:
      "Routinen Zeitplan Heartbeat Ruhezeiten proaktiv automatisch Aufgaben",
  },
  {
    id: "members",
    scope: "workspace",
    title: "Projekte & Mitglieder",
    description: "Gemeinsam arbeiten und Zugriffsrechte festlegen.",
    icon: Users,
    keywords:
      "Personen Einladungen Rollen Leser Verwalten Zusammenarbeit Projekt erstellen",
  },
  {
    id: "apps",
    scope: "workspace",
    title: "Apps & Sicherungen",
    description: "Die Einstellungen deiner Lumen-Apps direkt erreichen.",
    icon: Grid2X2,
    keywords:
      "Apps Vault Tresor Backup Sicherung Wiederherstellen Drive Fotos Inbox Projekte",
  },
  {
    id: "usage",
    scope: "workspace",
    title: "Speicherbelegung",
    description: "Dateien und App-Daten in diesem Projekt.",
    icon: HardDrive,
    keywords: "Dateien App Daten Cache Belegung Speicher",
  },
  {
    id: "storage",
    scope: "server",
    title: "Speicher",
    description: "Speicherziele, Reserven und Verschlüsselung für den Server.",
    icon: HardDrive,
    keywords:
      "Festplatte NAS Quota Limit Speicherplatz Reserve verschlüsseln Storage Cache",
  },
  {
    id: "search-model",
    scope: "workspace",
    title: "Lokale Suche",
    description: "Das gemeinsame Suchmodell und seine Ressourcen.",
    icon: Search,
    keywords: "Semantisch Bedeutungssuche Download RAM Modelldaten Suchindex",
  },
  {
    id: "administration",
    scope: "server",
    title: "Verwaltung",
    description: "Serverzustand prüfen und Menschen einladen.",
    icon: Settings,
    keywords:
      "System Zustand CPU RAM Diagnose Nutzer Einladung Serververwaltung",
  },
] as const;
type Section = (typeof sections)[number];

function Destination({
  title,
  text,
  page,
  navigate,
}: {
  title: string;
  text: string;
  page: string;
  navigate: Props["navigate"];
}) {
  return (
    <button className="settings-destination" onClick={() => navigate(page)}>
      <span>
        <strong>{tr(title)}</strong>
        <small>{tr(text)}</small>
      </span>
      <ArrowUpRight size={19} />
    </button>
  );
}

export function SettingsPage(props: Props) {
  const { profile, space, onDirty, navigate } = props;
  const [selected, setSelected] = useState("general"),
    [query, setQuery] = useState("");
  const [visited, setVisited] = useState<string[]>(["general"]);
  const [drafts, setDrafts] = useState<Record<string, boolean>>({});
  const main = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const privateSpace = profile.workspaces.find((item) => item.private);
  const available = sections.filter(
    (item) =>
      (item.scope !== "server" || profile.user.admin) &&
      (item.id !== "connections" || privateSpace),
  );
  const current =
    available.find((item) => item.id === selected) ?? available[0];
  const tokens = query.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const results = available.filter((item) => {
    const words = [
      item.title,
      tr(item.title),
      item.description,
      tr(item.description),
      item.keywords,
      tr(item.keywords),
      scopes[item.scope],
      tr(scopes[item.scope]),
    ]
      .join(" ")
      .toLocaleLowerCase();
    return tokens.every((token) => words.includes(token));
  });
  const memoryDirty = useCallback(
    (dirty: boolean) =>
      setDrafts((old) =>
        old.memory === dirty ? old : { ...old, memory: dirty },
      ),
    [],
  );
  const personaDirty = useCallback(
    (dirty: boolean) =>
      setDrafts((old) =>
        old.persona === dirty ? old : { ...old, persona: dirty },
      ),
    [],
  );
  useEffect(() => {
    onDirty(Object.values(drafts).some(Boolean));
  }, [drafts, onDirty]);
  useEffect(() => () => onDirty(false), [onDirty]);
  function open(item: Section) {
    setSelected(item.id);
    setQuery("");
    setVisited((old) => (old.includes(item.id) ? old : [...old, item.id]));
    main.current?.scrollTo(0, 0);
    requestAnimationFrame(() =>
      main.current?.querySelector<HTMLElement>("h1")?.focus(),
    );
  }
  if (props.spacesOnly) return <WorkspaceSettings {...props} />;
  const destination = (title: string, text: string, page: string) => (
    <Destination title={title} text={text} page={page} navigate={navigate} />
  );
  function content(id: string) {
    switch (id) {
      case "general":
        return (
          <>
            <section className="panel form-panel">
              <h2>{tr("Dein Konto")}</h2>
              <div className="settings-row">
                <span>
                  <strong>{profile.user.name}</strong>
                  <small>{profile.user.email}</small>
                </span>
                <span className="settings-tag">
                  {tr(profile.user.admin ? "Administrator" : "Mitglied")}
                </span>
              </div>
              <div className="settings-row">
                <span>
                  <strong>{tr("Sprache")}</strong>
                  <small>
                    {tr("Wird sofort übernommen. Bei aktiviertem Abgleich auch auf deinen verbundenen Geräten.")}
                  </small>
                </span>
                <LanguageSwitch />
              </div>
              <div className="settings-row">
                <span>
                  <strong>{tr("Darstellung")}</strong>
                  <small>
                    {tr("Ruhige Kontraste für deine Einstellungen.")}
                  </small>
                </span>
                <span className="settings-tag">{tr("Graphit")}</span>
              </div>
            </section>
            <SyncedPreferences />
            <section className="panel form-panel">
              <h2>{tr("Schnell erreichen")}</h2>
              {["memory", "provider", "permissions"].map((id) => {
                const item = available.find((row) => row.id === id)!;
                return (
                  <button
                    className="settings-destination"
                    key={id}
                    onClick={() => open(item)}
                  >
                    <span>
                      <strong>{tr(item.title)}</strong>
                      <small>{tr(item.description)}</small>
                    </span>
                    <ChevronRight size={18} />
                  </button>
                );
              })}
            </section>
          </>
        );
      case "memory":
        return (
          <>
            <MemoryPreferences expanded onDirty={memoryDirty} />
            <button className="settings-destination" onClick={() => navigate("memory")}>
              <Brain size={20}/><span>{tr("Was Lumen über dich weiß")}</span><ChevronRight size={18}/>
            </button>
            <section className="panel form-panel">
              <h2>{tr("Verbundene Inhalte")}</h2>
              <p>
                {tr(
                  "Synchronisation und KI-Zugriff bleiben getrennt. Freigaben gelten im jeweiligen Projekt.",
                )}
              </p>
              {["permissions", "devices"].map((id) => {
                const item = available.find((row) => row.id === id)!;
                return (
                  <button
                    className="settings-destination"
                    key={id}
                    onClick={() => open(item)}
                  >
                    <span>
                      <strong>{tr(item.title)}</strong>
                      <small>{tr(item.description)}</small>
                    </span>
                    <ChevronRight size={18} />
                  </button>
                );
              })}
            </section>
          </>
        );
      case "persona":
        return <PersonaSettings onDirty={personaDirty} />;
      case "security":
        return <>{destination("Sicherungen", "Sicherungsstände und Wiederherstellung deiner Geräte prüfen.", "backups")}<MobileLogin /><AccountSecurity action={props.action} /></>;
      case "notifications":
        return (
          <section className="panel form-panel">
            <h2>{tr("Meldungen und ruhige Zeiten")}</h2>
            <p>
              {tr(
                "Servermeldungen findest du über die Glocke. Ruhezeiten legst du pro Routine fest; Desktop-Popups und deren Kanäle verwaltest du auf dem jeweiligen Gerät.",
              )}
            </p>
            {destination(
              "Meldungen",
              "Meldungen lesen, später erinnern lassen oder archivieren.",
              "notifications",
            )}
            {destination(
              "Ruhezeiten für Routinen",
              "Zeitfenster und Zeitzone je Routine einstellen.",
              "routines",
            )}
            {destination(
              "Verbundene Geräte",
              "Desktop-Verbindungen und Benachrichtigungsfreigaben prüfen.",
              "devices",
            )}
          </section>
        );
      case "connections":
        return (
          privateSpace && (
            <Services
              space={privateSpace}
              admin={profile.user.admin}
              action={props.action}
            />
          )
        );
      case "provider":
        return (
          <ProviderSetup workspace={space.id} admin={profile.user.admin} />
        );
      case "permissions":
        return <ConnectedPermissions space={space} navigate={navigate} />;
      case "devices":
        return (
          <section className="panel form-panel">
            <h2>{tr("Geräte und Synchronisation")}</h2>
            <p>
              {tr(
                "Lege pro Verbindung fest, welche Daten abgeglichen werden und welche Aufgaben ein Desktop übernehmen darf.",
              )}
            </p>
            {destination(
              "Geräte verwalten",
              "Verbindung, Fähigkeiten, Wake-on-LAN und Abgleich.",
              "devices",
            )}
            {destination(
              "Lumen Drive",
              "Dateien und Ordner des Projekts verwalten.",
              "files",
            )}
            {destination(
              "Lumen Notes",
              "Notizen, Sammlungen und Erinnerungen öffnen.",
              "note",
            )}
          </section>
        );
      case "automation":
        return (
          <section className="panel form-panel">
            <h2>{tr("Regelmäßig für dich da")}</h2>
            <p>
              {tr(
                "Jede Routine hat eigene Quellen, Dienstfreigaben, Zeitpläne und Ruhezeiten.",
              )}
            </p>
            {destination(
              "Automationen verwalten",
              "Routinen und Heartbeats einrichten oder pausieren.",
              "routines",
            )}
            {destination(
              "Aufträge und Änderungen",
              "Ausführungen, Freigaben und Ergebnisse prüfen.",
              "tasks",
            )}
          </section>
        );
      case "members":
        return <WorkspaceSettings {...props} spacesOnly={false} />;
      case "photos":
        return <PhotoSettings key={space.id} space={space} onDirty={props.onDirty} />;
      case "apps":
        return (
          <section className="panel form-panel">
            <h2>{tr("Lumen Apps")}</h2>
            {destination(
              "Lumen Vault & Sicherungen",
              "Tresore, Sicherungspläne und Wiederherstellung.",
              "vault",
            )}
            {destination(
              "Lumen Drive",
              "Dateien, Freigaben und Synchronisation.",
              "files",
            )}
            {destination(
              "Photos",
              "Sammlungen, Analyse und Datenschutz.",
              "photos",
            )}
            {destination(
              "Lumen Inbox",
              "Mailkonten und Kalender verbinden.",
              "inbox",
            )}
            {destination(
              "Alle Lumen Apps",
              "Die Apps dieses Servers öffnen.",
              "apps",
            )}
          </section>
        );
      case "usage":
        return <StorageUsage workspace={space.id} />;
      case "storage":
        return <StorageSettings />;
      case "search-model":
        return <MemorySearchStatus workspace={space.id} />;
      case "administration":
        return (
          <section className="panel form-panel">
            <h2>{tr("Serververwaltung")}</h2>
            {destination(
              "Lumen System",
              "Ressourcen und den Zustand deines Servers prüfen.",
              "desktop-system",
            )}
            <button
              className="settings-destination"
              onClick={() =>
                open(available.find((row) => row.id === "members")!)
              }
            >
              <span>
                <strong>{tr("Menschen einladen")}</strong>
                <small>
                  {tr("Konten, Projekte und Mitgliedschaften verwalten.")}
                </small>
              </span>
              <ChevronRight size={18} />
            </button>
          </section>
        );
    }
  }
  return (
    <div className="settings-layout">
      <aside
        className="settings-sidebar"
        aria-label={tr("Einstellungskategorien")}
      >
        <h2>{tr("Einstellungen")}</h2>
        <label className="settings-search">
          <Search size={17} />
          <input
            ref={search}
            type="search"
            placeholder={tr("Einstellung suchen …")}
            aria-label={tr("Einstellungen durchsuchen")}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") setQuery("");
              if (e.key === "Enter" && tokens.length && results[0]) {
                e.preventDefault();
                open(results[0]);
              }
            }}
          />
        </label>
        <div className="settings-scopes" aria-label={tr("Geltungsbereich")}>
          {(Object.keys(scopes) as Scope[])
            .filter((scope) => scope !== "server" || profile.user.admin)
            .map((scope) => (
              <button
                key={scope}
                aria-pressed={current.scope === scope}
                onClick={() =>
                  open(available.find((item) => item.scope === scope)!)
                }
              >
                {tr(scopes[scope])}
              </button>
            ))}
        </div>
        <nav aria-label={tr("Einstellungen")}>
          {available
            .filter((item) => item.scope === current.scope)
            .map((item) => (
              <button
                key={item.id}
                aria-current={current.id === item.id ? "page" : undefined}
                onClick={() => open(item)}
              >
                <item.icon size={21} />
                <span>{tr(item.title)}</span>
                {drafts[item.id] && (
                  <span
                    className="settings-unsaved"
                    title={tr("Ungespeicherte Änderungen")}
                  >
                    •
                  </span>
                )}
              </button>
            ))}
        </nav>
        <button className="settings-apps" onClick={() => navigate("apps")}>
          <Grid2X2 size={20} />
          {tr("Lumen Apps")}
          <ArrowUpRight size={16} />
        </button>
      </aside>
      <div className="settings-main" ref={main}>
        <div className="settings-breadcrumb">
          {tr(scopes[current.scope])}
          <ChevronRight size={13} />
          {current.scope === "workspace" ? space.title : tr(current.title)}
        </div>
        <header className="settings-heading">
          <h1 tabIndex={-1}>
            {tr(tokens.length ? "Einstellungen durchsuchen" : current.title)}
          </h1>
          <p>
            {tr(
              tokens.length
                ? "Ergebnisse aus allen verfügbaren Bereichen."
                : current.description,
            )}
          </p>
        </header>
        {tokens.length > 0 && (
          <section
            className="panel settings-results"
            aria-label={tr("Suchergebnisse")}
          >
            <div className="settings-results-heading">
              <span role="status">
                {results.length} {tr("Treffer")}
              </span>
              <button
                onClick={() => {
                  setQuery("");
                  search.current?.focus();
                }}
                aria-label={tr("Suche schließen")}
              >
                <X size={18} />
              </button>
            </div>
            {results.map((item) => (
              <button
                className="settings-destination"
                key={item.id}
                onClick={() => open(item)}
              >
                <item.icon size={20} />
                <span>
                  <strong>{tr(item.title)}</strong>
                  <small>
                    {tr(scopes[item.scope])} · {tr(item.description)}
                  </small>
                </span>
                <ChevronRight size={18} />
              </button>
            ))}
            {!results.length && (
              <p>
                {tr(
                  "Keine passende Einstellung gefunden. Versuche einen anderen Suchbegriff.",
                )}
              </p>
            )}
          </section>
        )}
        {/* Keep visited forms mounted: changing categories must not discard drafts. */}
        {available
          .filter((item) => visited.includes(item.id))
          .map((item) => (
            <div
              className="settings-page"
              key={item.id}
              hidden={tokens.length > 0 || current.id !== item.id}
            >
              {content(item.id)}
            </div>
          ))}
      </div>
    </div>
  );
}
