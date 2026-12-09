import { AppearanceChoice } from "./appearance";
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
  Info,
} from "lucide-react";
import { type Profile } from "./api";
import { tr, LanguageSwitch } from "./i18n";
import { ProviderSetup } from "./provider-setup";
import { PersonaSettings } from "./persona";
import { MemoryPreferences } from "./memory-preferences";
import { MemorySearchStatus } from "./memory-search";
import { ConnectedPermissions } from "./connected-permissions";
import { StorageSettings, StorageUsage } from "./storage";
import { Services } from "./services";
import { AccountSecurity, AccountInvitations } from "./settings-existing";
import "./settings.css";
import about from "../../server/lumen_about.json";
import { AccountPhotoSettings } from "./photo-settings";
import {CodeBuildTargets} from "./code-build-targets";
import { Devices } from "./devices";
import { NotificationPreferences } from "./notifications";
import { EngineExtensions } from "./engine-extensions";
import { ServerUpdates } from "./server-updates";
import { DiagnosticsSettings } from "./diagnostics";
import { TokenUsage } from "./token-usage";

type Scope = "personal" | "apps" | "server";
type Props = {
  initialSection?: string;
  profile: Profile;
  action: (fn: () => Promise<unknown>) => Promise<void>;
  onDirty: (dirty: boolean) => void;
  navigate: (page: string) => void;
};
// Titles, texts and words come from the shared description of Lumen (`lumen_about`); only icons are the page's.
const scopes = about.settings.scopes as Record<Scope, string>;
const icons: Record<string, typeof Settings> = {
  "diagnostics": ShieldCheck,
  "updates": ShieldCheck,
  "extensions": Sparkles,
  "code-build": Monitor,
  "photos": Grid2X2,
  "general": Settings,
  "memory": Brain,
  "persona": Sparkles,
  "security": ShieldCheck,
  "notifications": Bell,
  "connections": Link,
  "provider": Sparkles,
  "permissions": ShieldCheck,
  "devices": Monitor,
  "automation": CalendarClock,
  "projects": Users,
  "apps": Grid2X2,
  "usage": HardDrive,
  "storage": HardDrive,
  "search-model": Search,
  "administration": Settings,
  "about": Info,
};
const sections = about.settings.sections.map(item => ({ ...item, scope: item.scope as Scope, icon: icons[item.id] }));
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
  const { profile, onDirty, navigate } = props;
  const [selected, setSelected] = useState(props.initialSection ?? "general"),
    [query, setQuery] = useState("");
  const [visited, setVisited] = useState<string[]>([props.initialSection ?? "general"]);
  const [drafts, setDrafts] = useState<Record<string, boolean>>({});
  const [navigationOpen, setNavigationOpen] = useState(false);
  const main = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const available = sections.filter(
    (item) =>
      (item.scope !== "server" || profile.user.admin),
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
  const photosDirty = useCallback(
    (dirty: boolean) => setDrafts(old => old.photos === dirty ? old : { ...old, photos: dirty }),
    [],
  );
  useEffect(() => {
    onDirty(Object.values(drafts).some(Boolean));
  }, [drafts, onDirty]);
  useEffect(() => () => onDirty(false), [onDirty]);
  function open(item: Section) {
    setSelected(item.id);
    setNavigationOpen(false);
    setQuery("");
    setVisited((old) => (old.includes(item.id) ? old : [...old, item.id]));
    main.current?.scrollTo(0, 0);
    requestAnimationFrame(() =>
      main.current?.querySelector<HTMLElement>("h1")?.focus(),
    );
  }
  const destination = (title: string, text: string, page: string) => (
    <Destination title={title} text={text} page={page} navigate={navigate} />
  );
  const buildDirty=useCallback((value:boolean)=>setDrafts(old=>old["code-build"]===value?old:{...old,"code-build":value}),[]);
  function content(id: string) {
    switch (id) {
      case "extensions": return <EngineExtensions services={()=>open(sections.find(item=>item.id==="connections")!)}/>;
      case "code-build": return <CodeBuildTargets owner={profile.user.id} dirty={buildDirty}/>;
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
              <AppearanceChoice />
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
                  "Synchronisation und KI-Zugriff bleiben getrennt. Freigaben gelten für die jeweiligen Inhalte.",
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
            <h2>{tr("Meldungen und Ruhezeit")}</h2>
            <NotificationPreferences />
            <p>
              {tr(
                "Servermeldungen findest du über die Glocke. In deiner einen Ruhezeit warten Meldungen und Inbox-Hinweise, und Lumen startet von sich aus nichts; Desktop-Popups und deren Kanäle verwaltest du auf dem jeweiligen Gerät.",
              )}
            </p>
            {destination(
              "Meldungen",
              "Meldungen lesen, später erinnern lassen oder archivieren.",
              "notifications",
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
            <Services
              admin={profile.user.admin}
              action={props.action}
            />
        );
      case "provider":
        return (
          <>
            <ProviderSetup admin={profile.user.admin} />
            <TokenUsage />
          </>
        );
      case "permissions":
        return <ConnectedPermissions navigate={navigate} />;
      case "devices":
        return <Devices action={props.action} />;
      case "automation":
        return (
          <section className="panel form-panel">
            <h2>{tr("Regelmäßig für dich da")}</h2>
            <p>
              {tr(
                "Jede Routine hat eigene Quellen, Dienstfreigaben und Zeitpläne. In deiner Ruhezeit läuft sie trotzdem; nur ihre Meldung wartet.",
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
      case "projects":
        return destination("Lumen Projekte", "Materialien, Gespräche und Aufgaben zusammenführen.", "projects");
      case "photos":
        return <AccountPhotoSettings profile={profile} onDirty={photosDirty} />;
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
        return <StorageUsage />;
      case "storage":
        return <StorageSettings />;
      case "updates":
        return <ServerUpdates active={current.id === "updates"} />;
      case "diagnostics":
        return <DiagnosticsSettings />;
      case "about":
        return (
          <section className="panel form-panel">
            <div className="settings-row">
              <span><strong>{tr("Lizenz")}</strong></span>
              <span className="settings-tag">{about.license}</span>
            </div>
            <a className="settings-destination" href="/notices/SOURCE.txt" target="_blank" rel="noopener noreferrer">
              <span>
                <strong>{tr("Quellcode")}</strong>
                <small>{tr("Wo der Quellcode dieser Version liegt und wie du ihn bekommst.")}</small>
              </span>
              <ArrowUpRight size={19} />
            </a>
          </section>
        );
      case "search-model":
        return <MemorySearchStatus />;
      case "administration":
        return (
          <section className="panel form-panel">
            <h2>{tr("Serververwaltung")}</h2>
            {destination(
              "Lumen System",
              "Ressourcen und den Zustand deines Servers prüfen.",
              "desktop-system",
            )}
            <AccountInvitations action={props.action} />
          </section>
        );
    }
  }
  return (
    <div className="settings-layout" data-navigation={navigationOpen} data-searching={tokens.length > 0}>
      <button className="settings-mobile-navigation" aria-expanded={navigationOpen} aria-controls="settings-categories" onClick={() => setNavigationOpen(value => !value)}>
        <span>{tr("Einstellungen")} · {tr(current.title)}</span><ChevronRight size={18}/>
      </button>
      <aside
        id="settings-categories"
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
          {tr(current.title)}
        </div>
        {(tokens.length > 0 || current.id !== "devices") && <header className="settings-heading">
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
        </header>}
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
