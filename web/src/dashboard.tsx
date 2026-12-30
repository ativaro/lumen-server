import { desktopRequirements } from "./desktop-requirements";
import { tr, locale } from "./i18n";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  House,
  ArrowRight,
  ChevronRight,
  Cpu,
  Database,
  Globe,
  Languages,
  LockKeyhole,
  Monitor,
  Smartphone,
  Server,
  ShieldCheck,
} from "lucide-react";
import { mobileSessionStatus } from "./mobile-device-details";
import { api } from "./api";
import { PhoneSetup } from "./web-push";
import { AppIcon } from "./app-icon";
import about from "../../server/lumen_about.json";
import { LumenHalo } from "./lumen-halo";
import "./today.css";
import { ActsSetup } from "./acts";

export function AppCatalog({
  go,
  compact = false,
}: {
  go: (page: string) => void;
  compact?: boolean;
}) {
  return (
    <div className={compact ? "server-apps" : "server-apps catalog"}>
      {[...about.catalog, ...(compact ? [] : about.catalog_full)].map(id => about.apps.find(row => row.id === id)!).map((app) => (
        <button key={app.id} onClick={() => go(app.id)}>
          <AppIcon name={app.icon!} size={compact ? 56 : 72} variant="app" />
          <strong>{tr(app.name)}</strong>
          <small>{tr(app.text)}</small>
        </button>
      ))}
    </div>
  );
}
type Device = {
  id: string;
  name: string;
  kind?: string;
  session_active?: boolean;
  revoked: boolean;
  last_seen: string | null;
  last_backup: string | null;
};
type Metrics = {
  scope: string;
  unavailable?: boolean;
  cpu_total: number;
  cpu_busy: number;
  memory_total: number;
  memory_used: number;
};
function when(value: string) {
  return new Date(value).toLocaleString(locale(), {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}
function online(d: Device) {
  return Boolean(d.last_seen && Date.now() - Date.parse(d.last_seen) < 90000);
}
const gb = (bytes: number) =>
  (bytes / 1024 ** 3).toLocaleString(locale(), { maximumFractionDigits: 1 }) +
  " GiB";
function Heading({
  title,
  link,
  action,
}: {
  title: string;
  link: string;
  action: () => void;
}) {
  return (
    <div className="section-title">
      <h2>{title}</h2>
      <button className="text-button" onClick={action}>
        {link}
        <ArrowRight size={14} />
      </button>
    </div>
  );
}

const firstSteps = {
  "server-backup": ["Serversicherung einrichten", "Mit einer verschlüsselten Kopie außerhalb des Servers kannst du Lumen auf einem neuen Rechner zurückholen."],
  updates: ["Updates von selbst installieren lassen", "Lumen sieht täglich zur gewählten Uhrzeit nach und installiert neue Versionen selbst."],
  security: ["Wiederherstellungscode erstellen", "Damit legst du ein neues Passwort fest, wenn du deins vergisst."],
} as const;
type Step = keyof typeof firstSteps;

/** What is still missing after the setup, on the start page until it is done or put off. Each row is read from the real
 * state and leads to the settings page that exists for it; nothing waits for any of them. */
export function FirstSteps({ user, admin, open }: { user: string; admin: boolean; open: (section: Step) => void }) {
  // "later" is kept by this browser, as the question about push messages is; on another one it asks once more.
  const later = "lumen-first-steps-later:" + user;
  const [steps, setSteps] = useState<Step[]>([]);
  useEffect(() => {
    if (localStorage.getItem(later)) return;
    let active = true;
    // What cannot be read is not offered.
    const missing = <T,>(step: Step, path: string, is: (state: T) => boolean) =>
      api<T>(path).then(state => is(state) ? step : null, () => null);
    void Promise.all([
      admin ? missing<{ available?: boolean; targets?: unknown[] }>("server-backup", "/server-backup", s => !!s.available && s.targets?.length === 0) : null,
      // A cluster ("helm") takes its updates from its release computer. Only the default is asked about: who chose has decided.
      admin ? missing<{ available?: boolean; manager?: string; mode?: string }>("updates", "/server-updates", s => !!s.available && s.manager !== "helm" && s.mode === "notify") : null,
      missing<{ codes?: number }>("security", "/security", s => s.codes === 0),
    ]).then(found => { if (active) setSteps(found.filter(step => step !== null)); });
    return () => { active = false; };
  }, [later, admin]);
  if (!steps.length) return null;
  return (
    <section className="today-steps" aria-labelledby="first-steps">
      <div className="section-title">
        <h2 id="first-steps">{tr("Erste Schritte")}</h2>
        <button className="text-button" onClick={() => { localStorage.setItem(later, "1"); setSteps([]); }}>{tr("Später")}</button>
      </div>
      <p>{tr("Nichts davon hält dich auf. Du findest alles auch in den Einstellungen.")}</p>
      <ul>
        {steps.map(step => <li key={step}><button type="button" onClick={() => open(step)}>
          <span><strong>{tr(firstSteps[step][0])}</strong><small>{tr(firstSteps[step][1])}</small></span>
          <ChevronRight size={18} />
        </button></li>)}
      </ul>
    </section>
  );
}

export function Dashboard({
  attention,
  act,
  openNote,
  connected,
  workerReady,
  go,
  steps,
  waiting,
  children,
}: {
  /** „Erste Schritte“; a browser only, the apps have their own. */
  steps?: ReactNode;
  /** „Worauf Lumen wartet“; a browser only as well. */
  waiting?: ReactNode;
  attention: ReactNode;
  /** The held step a notice points at: it opens „Lumen bleibt dran“ there. */
  act?: { id: string };
  openNote: (id: string) => void;
  connected: boolean;
  workerReady: boolean;
  go: (page: string) => void;
  children: ReactNode;
}) {
  const [devices, setDevices] = useState<Device[] | null>(null),
    [deviceError, setDeviceError] = useState(false);
  const [metrics, setMetrics] = useState<Metrics | null>(null),
    [history, setHistory] = useState<{ time: number; value: number }[]>([]);
  const previous = useRef<Metrics | null>(null);
  const [section,setSection]=useState('today'),[asked,setAsked]=useState<{id:string}>();
  useEffect(()=>{if(act){setSection('watch');setAsked(act);}},[act]);
  const views=[['today','Mein Tag'],['watch','Lumen bleibt dran']] as const;
  const [overviewOpen, setOverviewOpen] = useState(false);
  useEffect(() => {
    if (!overviewOpen || section!=='today') return;
    let active = true;
    const poll = () => {
      api<Device[]>("/devices")
        .then((rows) => {
          if (active) {
            setDevices(rows.filter((d) => !d.revoked));
            setDeviceError(false);
          }
        })
        .catch(() => {
          if (active) setDeviceError(true);
        });
      api<Metrics>("/system")
        .then((next) => {
          if (!active) return;
          const last = previous.current;
          if (next.unavailable) setHistory([]);
          if (
            !next.unavailable &&
            last &&
            !last.unavailable &&
            next.cpu_total > last.cpu_total
          ) {
            const value = Math.max(
              0,
              Math.min(
                100,
                (100 * (next.cpu_busy - last.cpu_busy)) /
                  (next.cpu_total - last.cpu_total),
              ),
            );
            setHistory((values) => [
              ...values.slice(-59),
              { time: Date.now(), value },
            ]);
          }
          previous.current = next;
          setMetrics(next);
        })
        .catch(() => {
          if (active) {
            setMetrics(null);
            previous.current = null;
            setHistory([]);
          }
        });
    };
    poll();
    const timer = setInterval(poll, 5000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [overviewOpen,section]);
  const backups = (devices ?? [])
    .filter((d) => d.last_backup)
    .sort((a, b) => Date.parse(b.last_backup!) - Date.parse(a.last_backup!));
  const cpu =
    metrics && !metrics.unavailable ? history.at(-1)?.value : undefined;
  const points = history
    .map(
      (sample, i) =>
        `${(i / Math.max(1, history.length - 1)) * 300},${110 - sample.value}`,
    )
    .join(" ");
  const [details, setDetails] = useState(false);
  return (
    <>
      {/* Panorama: the views of Heute in a left area column (on a phone a row above the content),
          the page head with its path and the view's name. */}
      <div className="today-layout">
      <nav className="today-views" aria-label={tr("Heute")}>
        <p className="eyebrow">{tr("HEUTE")}</p>
        {views.map(([key,label])=><button key={key} type="button" aria-current={section===key?'page':undefined} onClick={()=>{setAsked(undefined);setSection(key);}}>{tr(label)}</button>)}
      </nav>
      <div className="today-main">
      <header className="today-heading">
        <div><span className="crumb">{tr("Heute")} · {new Date().toLocaleDateString(locale(), {weekday:"long",day:"numeric",month:"long"})}</span>
          <h1>{tr(views.find(([key])=>key===section)?.[1] ?? "Mein Tag")}</h1></div>
      </header>
      {section==='watch'?<ActsSetup focus={asked}/>:<>
      <div className="today-presence"><LumenHalo/><div><strong>{tr("Mitteilungen")}</strong>
        <p>{tr("Ergebnisse aus deinen Routinen und Aufträgen. Erlaubte Arbeit läuft auch weiter, wenn du Lumen schließt.")}</p>
        <small>{!connected?tr("Verbindung unterbrochen. Angezeigte Ergebnisse können veraltet sein."):workerReady?tr("Mit deinem Server verbunden"):tr("Der Auftragsdienst ist gerade nicht bereit.")}</small></div></div>
      <PhoneSetup/>
      {steps}
      {attention}
      <section className="today-conversations"><Heading title={tr("Mit Lumen weiterdenken")} link={tr("Gespräche öffnen")} action={()=>go("conversations")}/>{children}</section>
      {/* Below the field she types in: it arrives late, and its „Beenden“ must not land where „Senden“ just stood. */}
      {waiting}
      <details className="dashboard-overview" open={overviewOpen} onToggle={e=>setOverviewOpen(e.currentTarget.open)}>
      <summary>{tr("Apps, Geräte & Serverstatus")}</summary>
      <div className="dashboard-grid">
        <div className="dashboard-left">
          <section className="panel apps-panel">
            <Heading
              title={tr("Deine Apps")}
              link={tr("Alle Apps")}
              action={() => go("apps")}
            />
            <AppCatalog go={go} compact />
          </section>
          <section className="panel devices-panel">
            <Heading
              title={tr("Verbundene Geräte")}
              link={tr("Alle Geräte")}
              action={() => go("devices")}
            />
            {deviceError ? (
              <p className="inline-notice" role="status">
                {tr("Geräte derzeit nicht erreichbar.")}
              </p>
            ) : devices === null ? (
              <p className="inline-notice">{tr("Geräte werden geladen …")}</p>
            ) : devices.length ? (
              devices.slice(0, 2).map((d) => (
                <button
                  key={d.id}
                  className="dashboard-device"
                  onClick={() => go("devices")}
                >
                  <span className="device-icon">
                    {d.kind === "mobile" ? <Smartphone size={24} /> : <Monitor size={24} />}
                  </span>
                  <span>
                    <strong>{d.name}</strong>
                    <small>
                      {d.kind === "mobile" ? tr(mobileSessionStatus(d.session_active)) : (
                        <>
                          <i className={online(d) ? "dot" : "dot offline"} />
                          {online(d)
                            ? "Online · Lumen Desktop"
                            : d.last_seen
                              ? tr("Zuletzt: ") + when(d.last_seen)
                              : tr("Wartet auf erste Verbindung")}
                        </>
                      )}
                    </small>
                  </span>
                  <ChevronRight size={16} />
                </button>
              ))
            ) : (
              <div className="device-empty">
                <Monitor size={27} />
                <p>{desktopRequirements()}</p>
                <button className="text-button" onClick={() => go("devices")}>
                  {tr("Desktop verbinden")}
                  <ArrowRight size={15} />
                </button>
              </div>
            )}
          </section>
        </div>
        <div className="dashboard-right">
          <section className="panel backup-panel">
            <Heading
              title={tr("Deine Sicherungen")}
              link={tr("Alle Sicherungen")}
              action={() => go("backups")}
            />
            <div className="backup-overview">
              <div className="backup-ring">
                <svg viewBox="0 0 160 160" aria-hidden="true">
                  <circle cx="80" cy="80" r="69" />
                  {!deviceError && backups.length > 0 && (
                    <circle className="ring-accent" cx="80" cy="80" r="69" />
                  )}
                </svg>
                <div>
                  <ShieldCheck size={29} />
                  <strong>
                    {deviceError
                      ? "—"
                      : devices === null
                        ? "…"
                        : backups.length}
                  </strong>
                  <small>
                    {backups.length === 1
                      ? tr("Gerät gesichert")
                      : tr("Geräte gesichert")}
                  </small>
                </div>
              </div>
              <div className="backup-copy">
                <h3>
                  <LockKeyhole size={18} />
                  {tr("Lokal verschlüsselt")}
                </h3>
                <p>
                  {deviceError ? (
                    tr("Sicherungsstatus nicht erreichbar.")
                  ) : backups.length ? (
                    <>
                      {tr("Letzte Bestätigung")}
                      <br />
                      {when(backups[0].last_backup!)}
                      <br />
                      {backups[0].name}
                    </>
                  ) : (
                    <>
                      {tr("Deine Daten verdienen")}
                      <br />
                      {tr("ein sicheres Zuhause.")}
                      <br />
                      {tr("Auf deinem Server.")}
                    </>
                  )}
                </p>
                <button className="text-button" onClick={() => go("backups")}>
                  {backups.length
                    ? tr("Sicherungen ansehen")
                    : tr("Sicherung einrichten")}
                  <ArrowRight size={15} />
                </button>
              </div>
            </div>
          </section>
          <section className="panel metrics-panel">
            <Heading
              title={tr("Server")}
              link={details ? tr("Weniger") : tr("Details")}
              action={() => setDetails(!details)}
            />
            <div className="metrics-body">
              <div className="cpu-chart">
                <svg
                  viewBox="0 0 300 120"
                  role="img"
                  aria-label={
                    cpu === undefined
                      ? tr("CPU-Messung wird vorbereitet")
                      : tr("CPU-Auslastung seit Öffnen der Übersicht")
                  }
                >
                  <defs>
                    <linearGradient id="cpu-fill" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#85ece0" stopOpacity=".23" />
                      <stop offset="100%" stopColor="#85ece0" stopOpacity="0" />
                    </linearGradient>
                  </defs>
                  {[10, 35, 60, 85, 110].map((y) => (
                    <line key={y} x1="0" x2="300" y1={y} y2={y} />
                  ))}
                  {[0, 60, 120, 180, 240, 300].map((x) => (
                    <line key={x} x1={x} x2={x} y1="10" y2="110" />
                  ))}
                  {history.length > 1 && (
                    <>
                      <polygon
                        points={`0,110 ${points} 300,110`}
                        fill="url(#cpu-fill)"
                      />
                      <polyline points={points} />
                    </>
                  )}
                </svg>
                <small>
                  {history.length > 1
                    ? `${new Date(history[0].time).toLocaleTimeString(locale())} – ${tr("jetzt")}`
                    : tr("Live-Messung startet …")}
                </small>
              </div>
              <dl>
                <div>
                  <Cpu size={22} />
                  <dt>{tr("CPU · Host")}</dt>
                  <dd>{cpu === undefined ? "—" : Math.round(cpu) + " %"}</dd>
                </div>
                <div>
                  <Database size={22} />
                  <dt>RAM · Host</dt>
                  <dd>
                    {metrics && !metrics.unavailable
                      ? gb(metrics.memory_used)
                      : "—"}
                  </dd>
                  <small>
                    {metrics && !metrics.unavailable
                      ? tr("von ") + gb(metrics.memory_total)
                      : tr("Nicht verfügbar")}
                  </small>
                </div>
              </dl>
            </div>
            <div className="health-strip">
              <span>
                <Globe size={18} />
                <small>
                  {tr("Verbindung")}
                  <strong className={connected ? "healthy" : "warning-text"}>
                    {connected ? "Online" : tr("Unterbrochen")}
                  </strong>
                </small>
              </span>
              <span>
                <Server size={18} />
                <small>
                  {tr("Auftragsdienst")}
                  <strong
                    className={
                      workerReady && connected ? "healthy" : "warning-text"
                    }
                  >
                    {!connected
                      ? tr("Unbekannt")
                      : workerReady
                        ? tr("Bereit")
                        : tr("Nicht bereit")}
                  </strong>
                </small>
              </span>
            </div>
            {details && (
              <p className="metric-details">
                {tr(
                  "Linux-Hostwerte, alle 5 Sekunden aktualisiert. Der Verlauf zeigt bis zu 5 Minuten seit Öffnen dieser Übersicht. RAM ohne verfügbaren Cache. Sicherungsvolumen wird noch nicht gemeldet.",
                )}
              </p>
            )}
          </section>
        </div>
      </div>
      </details>
      </>}
      </div>
      </div>
    </>
  );
}
