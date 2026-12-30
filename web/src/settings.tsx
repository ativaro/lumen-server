import { AppearanceChoice } from "./appearance";
import { InstallApp } from "./install-app";
import { SyncedPreferences } from "./sync-preferences";
import { MobileLogin } from "./mobile-login";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { X, Brain, ChevronLeft, ChevronRight, ArrowUpRight } from "lucide-react";
import { AppIcon } from "./app-icon";
import { type Profile } from "./api";
import { tr, LanguageSwitch } from "./i18n";
import { ProviderSetup } from "./provider-setup";
import { PersonaSettings } from "./persona";
import { MemoryPreferences } from "./memory-preferences";
import { MemorySearchStatus } from "./memory-search";
import { ConnectedPermissions } from "./connected-permissions";
import { StorageSettings, StorageUsage } from "./storage";
import { Services } from "./services";
import { People } from "./people";
import { AccountSecurity, AccountInvitations, MeetingCheck } from "./settings-existing";
import "./settings.css";
import about from "../../server/lumen_about.json";
import { News } from "./news-list";
import { AccountPhotoSettings } from "./photo-settings";
import {CodeBuildTargets} from "./code-build-targets";
import { Devices } from "./devices";
import { NotificationPreferences } from "./notifications";
import { EngineExtensions } from "./engine-extensions";
import { ServerBackup } from "./server-backup";
import { ServerRemote } from "./server-remote";
import { ServerAddresses } from "./server-addresses";
import { ServerUpdates } from "./server-updates";
import { DiagnosticsSettings } from "./diagnostics";
import { TokenUsage } from "./token-usage";
import { MicrosoftSetup } from "./inbox-oauth";
import { TextLanguages } from "./text-languages";

type Props = {
  selection: {kind: string; id: string} | null;
  select: (selection: {kind: string; id: string}) => void;
  profile: Profile;
  browser: boolean;
  action: (fn: () => Promise<unknown>) => Promise<void>;
  onDirty: (dirty: boolean) => void;
  navigate: (page: string) => void;
};
// Titles, texts and words come from the shared description of Lumen (`lumen_about`); only icons are the page's.
const groupIcons: Record<string, string> = {
  me: "companion", lumen: "settings", connections: "desktop", data: "drive", admin: "server",
};
const icons: Record<string, string> = {
  "general": "settings",
  "notifications": "notification",
  "security": "vault",
  "diagnostics": "system",
  "about": "node",
  "persona": "companion",
  "memory": "wissen",
  "provider": "node",
  "extensions": "code",
  "automation": "updater",
  "projects": "workbench",
  "search-model": "search",
  "devices": "desktop",
  "connections": "node",
  "permissions": "wissen",
  "usage": "drive",
  "photos": "photos",
  "apps": "vault",
  "administration": "household",
  "people": "workbench",
  "storage": "server",
  "server-backup": "backups",
  "server-addresses": "server",
  "remote": "mobile",
  "updates": "updater",
  "code-build": "code",
  "microsoft": "inbox",
};
type Section = (typeof about.settings.sections)[number];
type Entry = Section | (typeof about.settings.links)[number];
const management = new Set(about.settings.sections.filter(item => item.scope === "server").map(item => item.id));
const formerTitles: Record<string, string[]> = {
  general: ["Allgemein"], notifications: ["Benachrichtigungen", "Meldungen und Ruhezeit"], security: ["Sicherheit"],
  diagnostics: ["Hilfe & Diagnose"], about: ["Über"], persona: ["Persona"],
  memory: ["Gedächtnis & Lernen"], provider: ["KI & Modelle"], extensions: ["Fähigkeiten & Erweiterungen"],
  automation: ["Automationen"], "search-model": ["Lokale Suche"], projects: ["Projekte & Mitglieder"],
  devices: ["Geräte & Abgleich"], permissions: ["Notes & Freigaben", "Wissen & Freigaben"],
  apps: ["Apps & Sicherungen"], administration: ["Verwaltung"], storage: ["Speicher"], updates: ["Updates"],
};
const normalize = (text: string) => text.trim().toLowerCase().normalize("NFD").replace(/\p{M}/gu, "").replaceAll("ß", "ss");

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

function roleLabel(user: Profile["user"], browser: boolean) {
  const role = user.account_role;
  const plainBrowser = browser && !("device_kind" in user || "device_id" in user ||
    "desktop_app" in user || "capabilities" in user);
  if (plainBrowser && typeof user.admin === "boolean" && role === undefined)
    return tr(user.admin ? "Verwalter" : "Mitglied");
  const device = user.device_id && (user.device_kind === "mobile" || user.device_kind === "desktop");
  if ((role === "admin" || role === "member") &&
      (plainBrowser ? user.admin === (role === "admin") : device && user.admin === false))
    return tr(role === "admin" ? "Verwalter" : "Mitglied");
  return tr("Rolle unbekannt");
}

export function SettingsPage(props: Props) {
  const { profile, onDirty, navigate } = props;
  const [query, setQuery] = useState("");
  const [lastSearch, setLastSearch] = useState<{query: string; origin: Props["selection"]; target: string}>();
  const [visited, setVisited] = useState<string[]>([]);
  const [drafts, setDrafts] = useState<Record<string, boolean>>({});
  const main = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const available = about.settings.sections.filter(item => !management.has(item.id) || profile.user.admin);
  const people = available.find(item => item.id === "people");
  const groups = about.settings.groups.map(group => ({
    ...group,
    items: group.sections.flatMap<Entry>(id => {
      const section = available.find(item => item.id === id);
      return section ? [section, ...about.settings.links.filter(link => link.after === id)] : [];
    }),
  })).filter(group => group.items.length);
  const { selection, select } = props;
  const waitingForRole = !profile.user.admin && profile.user.account_role === null &&
    selection?.kind === "settings" && management.has(selection.id);
  useEffect(() => {
    if (profile.user.admin) return;
    setVisited(old => old.some(id => management.has(id)) ? old.filter(id => !management.has(id)) : old);
    // Hide management immediately. Only a confirmed role change discards the route.
    if (!waitingForRole && selection?.kind === "settings" && management.has(selection.id))
      select({kind: "settings-group", id: "me"});
  }, [profile.user.admin, waitingForRole, selection, select]);
  const current = selection?.kind === "settings" ? available.find(item => item.id === selection.id) : undefined;
  const group = groups.find(g => current ? g.items.includes(current) : selection?.kind === "settings-group" && g.id === selection.id) ?? groups[0];
  const previousSearch = lastSearch && current?.id === lastSearch.target ? lastSearch.query : "";
  const term = normalize(query);
  // A restart can temporarily unmount the admin panel. Keep the starting sequence
  // for this person, also while she looks at another page of the settings.
  const updateSequence = useRef<number | undefined>(undefined);
  const followingUpdate = selection?.kind === "settings" && selection.id === "updates" &&
    !term && (profile.user.admin || waitingForRole);
  useLayoutEffect(() => {
    updateSequence.current = undefined;
  }, [profile.user.id]);
  const tokens = term.split(/\s+/);
  const matchingGroup = groups.find(g => [g.title, tr(g.title)].some(title => normalize(title) === term));
  const results = !term ? [] : groups.flatMap(g => g.items.filter(item => {
    if (matchingGroup) return g === matchingGroup;
    const words = normalize([item.title, tr(item.title), item.description, tr(item.description),
      item.keywords, tr(item.keywords), ...(formerTitles[item.id] ?? []).flatMap(title => [title, tr(title)])].join(" "));
    return tokens.every(token => words.includes(token));
  }).map(item => ({ item, group: g.title })));
  useEffect(() => {
    if (current) setVisited(old => old.includes(current.id) ? old : [...old, current.id]);
  }, [current]);
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented ||
          document.querySelector("dialog[open]") || (event.target instanceof Element &&
            event.target.closest("input, textarea, select, [contenteditable]"))) return;
      event.preventDefault();
      search.current?.focus();
      search.current?.select();
    };
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);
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
  // The same mounted settings page handles clicks and browser Back/Forward.
  const previousSelection = useRef(selection);
  useLayoutEffect(() => {
    if (previousSelection.current === selection) return;
    // Keep search text in this tab's component only, never in the address or history.
    const returning = lastSearch && previousSelection.current?.id === lastSearch.target &&
      lastSearch.origin?.kind === selection?.kind && lastSearch.origin?.id === selection?.id;
    previousSelection.current = selection;
    setQuery(returning ? lastSearch.query : "");
    const frame = requestAnimationFrame(() => {
      main.current?.scrollTo(0, 0);
      const target = returning ? search.current : main.current?.querySelector<HTMLElement>("h1:not([hidden] *)");
      target?.focus({preventScroll: true});
      if (window.matchMedia("(max-width: 760px)").matches) main.current?.closest(".settings-layout")?.scrollIntoView();
    });
    return () => cancelAnimationFrame(frame);
  }, [selection, lastSearch]);
  function show(kind: string, id: string) {
    setLastSearch(kind === "settings" && term ? {query, origin: selection, target: id} : undefined);
    setQuery("");
    select({kind, id});
  }
  function open(item: Section) {
    show("settings", item.id);
  }
  const destination = (title: string, text: string, page: string) => (
    <Destination title={title} text={text} page={page} navigate={navigate} />
  );
  const buildDirty=useCallback((value:boolean)=>setDrafts(old=>old["code-build"]===value?old:{...old,"code-build":value}),[]);
  function content(id: string) {
    switch (id) {
      case "extensions": return <EngineExtensions services={()=>open(available.find(item=>item.id==="connections")!)}/>;
      case "code-build": return <CodeBuildTargets owner={profile.user.id} dirty={buildDirty}/>;
      case "microsoft": return <MicrosoftSetup />;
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
                  {role}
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
              {current?.id === "general" && <TextLanguages />}
              {current?.id === "general" && <AppearanceChoice />}
              {current?.id === "general" && <InstallApp />}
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
        return <>{destination("Gerätesicherungen", "Sicherungen prüfen und Daten wiederherstellen", "backups")}<MobileLogin /><AccountSecurity action={props.action} /></>;
      case "notifications":
        return (
          <section className="panel form-panel">
            <NotificationPreferences />
            <p>
              {tr(
                "Mitteilungen des Servers findest du über die Glocke. In deiner einen Ruhezeit warten Mitteilungen, auch die aus der Inbox, und Lumen startet von sich aus nichts; Desktop-Popups und deren Kanäle verwaltest du auf dem jeweiligen Gerät.",
              )}
            </p>
            {destination(
              "Mitteilungen",
              "Mitteilungen lesen, später erinnern lassen oder archivieren.",
              "notifications",
            )}
            {destination(
              "Verbundene Geräte",
              "Desktop-Verbindungen und Freigaben für Mitteilungen prüfen.",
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
                "Jede Routine hat eigene Quellen, Dienstfreigaben und Zeitpläne. In deiner Ruhezeit läuft sie trotzdem; nur ihre Mitteilung wartet.",
              )}
            </p>
            {destination(
              "Routinen verwalten",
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
            {destination(
              "Lumen Vault",
              "Passwörter und Geheimnisse.",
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
      case "server-backup":
        return <ServerBackup active={current?.id === id && !term} />;
      case "remote": return current?.id === id && !term && <ServerRemote />;
      case "server-addresses": return <ServerAddresses />;
      case "updates":
        return <ServerUpdates active={followingUpdate} before={updateSequence} />;
      case "diagnostics":
        return <DiagnosticsSettings />;
      case "about":
        return (<>
          <section className="panel form-panel">
            <div className="settings-row">
              <span><strong>{tr("Lizenz")}</strong></span>
              <span className="settings-tag">{about.license}</span>
            </div>
            {profile.revision && <div className="settings-row">
              <span><strong>{tr("Version {0}").replace("{0}", () => profile.revision!.slice(0, 9))}</strong></span>
            </div>}
            <a className="settings-destination" href="/notices/SOURCE.txt" target="_blank" rel="noopener noreferrer">
              <span>
                <strong>{tr("Quellcode")}</strong>
                <small>{tr("Wo der Quellcode dieser Version liegt und wie du ihn bekommst.")}</small>
              </span>
              <ArrowUpRight size={19} />
            </a>
          </section>
          <News />
        </>
        );
      case "search-model":
        return <MemorySearchStatus />;
      case "people":
        return current?.id === id && !term && (
          <People key={profile.user.id} userId={profile.user.id}
            invite={() => open(available.find(item => item.id === "administration")!)} />
        );
      case "administration":
        return (
          <section className="panel form-panel">
            <h2>{tr("Serververwaltung")}</h2>
            {destination(
              "Lumen System",
              "Verbundener Desktop",
              "desktop-system",
            )}
            {people && <button className="settings-destination" onClick={() => open(people)}>
              <strong>{tr(people.title)}</strong><ChevronRight size={19} />
            </button>}
            <AccountInvitations action={props.action} />
            <MeetingCheck />
          </section>
        );
    }
  }
  const role = roleLabel(profile.user, props.browser);
  const initials = profile.user.name.trim().split(/\s+/).slice(0, 2).map(word => word[0]).join("").toUpperCase();
  function entry(item: Entry, groupName?: string) {
    const account = !groupName && item.id === "general";
    const label = account ? profile.user.name + " · " + tr(item.title) : tr(item.title);
    const description = "setting-" + item.id;
    const copy = (
      <span className="settings-copy">
        <strong>{account ? profile.user.name : tr(item.title)}</strong>
        <small id={description}>
          {groupName && tr(groupName) + " · "}
          {account ? tr(item.title) : tr(item.description)}
        </small>
      </span>
    );
    // Keep this tab's unsaved forms and search intact when following an app URL.
    if ("href" in item) return (
      <a key={item.id} data-link={item.id} className="settings-entry" href={item.href}
        target="_blank" rel="noopener noreferrer" aria-label={label} aria-describedby={description}>
        <AppIcon name={item.icon} size={22} />{copy}<ArrowUpRight size={18} />
      </a>
    );
    return (
      <button key={item.id} data-section={item.id} className="settings-entry"
        aria-label={label} aria-describedby={account ? description + " account-role" : description} onClick={() => open(item)}>
        {account ? <span className="settings-initials">{initials}</span> : <AppIcon name={icons[item.id]} size={22} />}
        {copy}
        {account && <span id="account-role">{role}</span>}
        {drafts[item.id] && <span className="settings-unsaved" title={tr("Ungespeicherte Änderungen")}>•</span>}
        <ChevronRight size={18} />
      </button>
    );
  }
  return (
    <div className="settings-layout">
      <aside className="settings-sidebar">
        <h2>{tr("Einstellungen")}</h2>
        <nav aria-label={tr("Einstellungsgruppen")}>
          {groups.map(g => (
            <button key={g.id} aria-current={!term && group === g ? "page" : undefined}
              onClick={() => show("settings-group", g.id)}>
              <AppIcon name={groupIcons[g.id]} size={22} />{tr(g.title)}
            </button>
          ))}
        </nav>
        <div className="settings-account">{tr("Angemeldet als")}<br/>{profile.user.name} · {role}</div>
      </aside>
      <div className="settings-mobile">
        <select aria-label={tr("Gruppe wählen")} value={group.id} onChange={e => show("settings-group", e.target.value)}>
          {groups.map(g => <option value={g.id} key={g.id}>{tr(g.title)}</option>)}
        </select>
      </div>
      <div className="settings-main" ref={main}>
        <div className="settings-inner">
          <header className="settings-heading">
            <div>
              {current && !term ? (
                <button className="settings-back" onClick={() => {
                  if (!previousSearch) return show("settings-group", group.id);
                  setQuery(previousSearch);
                  search.current?.focus();
                }}>
                  <ChevronLeft size={18}/>{tr(previousSearch ? "Suchergebnisse" : group.title)}
                </button>
              ) : <small>{tr("Einstellungen")}</small>}
              {(term || current?.id !== "devices") && (
                <h1 tabIndex={-1}>{tr(term ? "Suchergebnisse" : current?.title ?? group.title)}</h1>
              )}
            </div>
            <label className="settings-search">
              <AppIcon name="search" size={20}/>
              <input type="search" ref={search} autoComplete="off" aria-keyshortcuts="/"
                placeholder={tr("Einstellungen suchen")} aria-label={tr("Einstellungen durchsuchen")}
                value={query} onChange={e => setQuery(e.target.value)}
                onKeyDown={e => {
                  if (e.key === "Escape") setQuery("");
                  if (e.key === "Enter" && results[0]) {
                    e.preventDefault();
                    main.current?.querySelector<HTMLElement>(".settings-results .settings-entry")?.click();
                  }
                }}/>
              <kbd>/</kbd>
            </label>
          </header>
          {term ? (
            <section className="settings-results" aria-label={tr("Suchergebnisse")}>
              <div className="settings-results-heading">
                <span role="status">{results.length} {tr("Treffer")}</span>
                <button onClick={() => { setQuery(""); search.current?.focus(); }} aria-label={tr("Suche schließen")}>
                  <X size={18}/>
                </button>
              </div>
              {results.map(row => entry(row.item, row.group))}
              {!results.length && <p>{tr("Keine passende Einstellung gefunden. Versuche einen anderen Suchbegriff.")}</p>}
            </section>
          ) : waitingForRole ? (
            <p role="status">{tr("Verbindung wird geprüft …")}</p>
          ) : current ? (
            current.id !== "devices" && current.id !== "updates" && <p className="settings-description">{tr(current.description)}</p>
          ) : (
            <nav className="settings-overview" aria-label={tr("Einstellungen")}>
              {group.items.map(item => {
                if (item.id === "general") return (
                  <div key={item.id}>
                    {entry(item)}
                    <div className="settings-row"><strong>{tr("Sprache")}</strong><LanguageSwitch /></div>
                    <AppearanceChoice />
                    <InstallApp />
                  </div>
                );
                if (item.id === "diagnostics") return (
                  <div key={item.id}><h2>{tr("Hilfe und Informationen")}</h2>{entry(item)}</div>
                );
                return entry(item);
              })}
            </nav>
          )}
          {/* Keep visited forms mounted: changing groups must not discard drafts. */}
          {available.filter(item => item === current || visited.includes(item.id)).map(item => (
            <div className="settings-page" key={item.id} hidden={!!term || current !== item}>
              {content(item.id)}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
