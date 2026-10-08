import { tr, locale } from "./i18n";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Camera,
  Headphones,
  House,
  ArrowRight,
  BookOpen,
  Check,
  ChevronRight,
  Clock,
  Cpu,
  Database,
  FileText,
  Folder,
  GitBranch,
  Globe,
  Languages,
  LoaderCircle,
  LockKeyhole,
  Mail,
  MessageCircle,
  Monitor,
  Server,
  ShieldCheck,
  X,
  Bell,
} from "lucide-react";
import { api, states, type Task } from "./api";
import { Empty } from "./ui";
import { ProjectSuggestions } from "./project-watch";

const apps = [
  { id: "photos", name: "Lumen Fotos", icon: Camera, text: "Deine Fotos. An ihrem Ort." },
  {
    id: "files",
    name: "Drive",
    icon: Folder,
    text: "Deine Dateien. Immer da.",
  },
  {
    id: "note",
    name: "Wissen",
    icon: BookOpen,
    text: "Sammeln. Finden. Verstehen.",
  },
  {
    id: "vault",
    name: "Vault",
    icon: LockKeyhole,
    text: "Passwörter und Sicherungen.",
  },
  {
    id: "inbox",
    name: "Inbox",
    icon: Mail,
    text: "Private Post. Bewusst versenden.",
  },
  {
    id: "translate",
    name: "Translate",
    icon: Languages,
    text: "Übersetzen. Überarbeiten. Korrigieren.",
  },
  {
    id: "projects",
    name: "Projekte",
    icon: GitBranch,
    text: "Projekte, Vorhaben und Aufgaben.",
  },
];
export function AppCatalog({
  go,
  compact = false,
}: {
  go: (page: string) => void;
  compact?: boolean;
}) {
  return (
    <div className={compact ? "server-apps" : "server-apps catalog"}>
      {[
        ...apps,
        ...(!compact
          ? [
              {id:"notifications",name:"Notification",icon:Bell,text:tr("Meldungen, Ergebnisse und Erinnerungen")},
              {
                id: "household",
                name: tr("Haushalt"),
                icon: House,
                text: tr("Verträge, Geräte und Fristen."),
              },
              {
                id: "media",
                name: "Meeting & Radio",
                icon: Headphones,
                text: tr("Aufnahmen, Transkripte und Hörskripte."),
              },
              {
                id: "reader",
                name: "Reader",
                icon: BookOpen,
                text: tr("Dokumente lesen und markieren."),
              },
              {
                id: "desktop-system",
                name: tr("System"),
                icon: Cpu,
                text: tr("System, Sound und Arbeitsmodi am Desktop."),
              },
              {
                id: "routines",
                name: tr("Routinen"),
                icon: Clock,
                text: tr("Zeitpläne und proaktive Aufträge."),
              },
              {
                id: "spaces",
                name: tr("Arbeitsräume"),
                icon: GitBranch,
                text: tr("Gemeinsam an einem Ort."),
              },
            ]
          : []),
      ].map((app) => (
        <button key={app.id} onClick={() => go(app.id)}>
          <app.icon size={31} strokeWidth={1.6} />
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

export function Dashboard({
  workspace,
  openNote,
  tasks,
  connected,
  workerReady,
  go,
  selectTask,
  children,
}: {
  workspace: string;
  openNote: (id: string) => void;
  tasks: Task[];
  connected: boolean;
  workerReady: boolean;
  go: (page: string) => void;
  selectTask: (task: Task) => void;
  children: ReactNode;
}) {
  const [devices, setDevices] = useState<Device[] | null>(null),
    [deviceError, setDeviceError] = useState(false);
  const [metrics, setMetrics] = useState<Metrics | null>(null),
    [history, setHistory] = useState<{ time: number; value: number }[]>([]),
    [filter, setFilter] = useState("all");
  const previous = useRef<Metrics | null>(null);
  useEffect(() => {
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
  }, []);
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
  const visible = tasks
    .filter(
      (t) =>
        filter === "all" ||
        (filter === "active"
          ? [
              "running",
              "queued",
              "waiting_device",
              "waiting_approval",
            ].includes(t.state)
          : t.state === "completed"),
    )
    .slice(0, 4);
  const [details, setDetails] = useState(false);
  return (
    <>
      <section className="server-hero">
        <div>
          <h1>{tr("Dein Server arbeitet weiter.")}</h1>
          <p>{tr("Alles im Blick. Überall erreichbar.")}</p>
        </div>
        <div className="hero-status">
          <span>
            <i className={connected ? "dot" : "dot warning"} />
            {connected ? "Online" : tr("Verbindung unterbrochen")}
          </span>
          <strong>Lumen Server</strong>
          <small>
            {workerReady
              ? tr("Für dich da. Auch wenn du gehst.")
              : tr("Auftragsdienst wird geprüft.")}
          </small>
        </div>
        <p className="hero-motto">
          {tr("Deine Daten.")}
          <br />
          {tr("Deine Unabhängigkeit.")}
          <br />
          {tr("Ein hellerer Morgen.")}
        </p>
      </section>
      <ProjectSuggestions key={workspace} workspace={workspace} openNote={openNote} configure={() => go("projects")} />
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
                    <Monitor size={24} />
                  </span>
                  <span>
                    <strong>{d.name}</strong>
                    <small>
                      <i className={online(d) ? "dot" : "dot offline"} />
                      {online(d)
                        ? "Online · Lumen Desktop"
                        : d.last_seen
                          ? tr("Zuletzt: ") + when(d.last_seen)
                          : tr("Wartet auf erste Verbindung")}
                    </small>
                  </span>
                  <ChevronRight size={16} />
                </button>
              ))
            ) : (
              <div className="device-empty">
                <Monitor size={27} />
                <p>{tr("Dein Desktop, immer verbunden.")}</p>
                <button className="text-button" onClick={() => go("devices")}>
                  {tr("Desktop verbinden")}
                  <ArrowRight size={15} />
                </button>
              </div>
            )}
          </section>
        </div>
        <section className="panel activity-panel">
          <div className="section-title">
            <h2>{tr("Was gerade läuft")}</h2>
            <select
              aria-label={tr("Aufträge filtern")}
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            >
              <option value="all">{tr("Alle")}</option>
              <option value="active">{tr("Aktiv")}</option>
              <option value="completed">{tr("Erledigt")}</option>
            </select>
          </div>
          {visible.length ? (
            <div className="activity-timeline">
              {visible.map((t) => (
                <article className={"activity " + t.state} key={t.id}>
                  <i className="timeline-dot" />
                  <button
                    className="activity-button"
                    onClick={() => selectTask(t)}
                  >
                    <span className="activity-icon">
                      {t.state === "completed" ? (
                        <Check />
                      ) : t.state === "running" ? (
                        <LoaderCircle className="spin" />
                      ) : t.state === "failed" ? (
                        <X />
                      ) : (
                        <FileText />
                      )}
                    </span>
                    <span className="activity-info">
                      <span className="activity-heading">
                        <strong>{t.title}</strong>
                        <time dateTime={t.created}>{when(t.created)}</time>
                      </span>
                      <span className="activity-state">
                        {tr(states[t.state] ?? t.state)}
                      </span>
                      {t.state === "running" && (
                        <span
                          className="running-track"
                          role="progressbar"
                          aria-label={tr("Auftrag wird bearbeitet")}
                        >
                          <i />
                        </span>
                      )}
                      <span className="activity-description">
                        {t.state === "completed"
                          ? tr("Ergebnis ansehen")
                          : t.state === "running"
                            ? tr("Läuft auf deinem Server.")
                            : t.state === "failed"
                              ? tr("Details zur Fehlermeldung ansehen")
                              : t.state === "waiting_device"
                                ? tr("Wird auf deinem Desktop fortgesetzt.")
                                : tr("Auftrag öffnen")}
                      </span>
                    </span>
                    <ChevronRight size={16} />
                  </button>
                </article>
              ))}
            </div>
          ) : (
            <div className="activity-empty">
              <Empty
                icon={MessageCircle}
                title={
                  filter === "all"
                    ? tr("Platz für deinen nächsten Schritt.")
                    : tr("Hier ist gerade alles ruhig.")
                }
                text={
                  filter === "all"
                    ? tr(
                        "Stelle Lumen unten eine Frage. Dein Auftrag läuft weiter, auch wenn du den Browser schließt.",
                      )
                    : tr("Aufträge mit diesem Status erscheinen hier.")
                }
              />
              <button className="secondary" onClick={() => go("routines")}>
                <Clock size={16} />
                {tr("Routine einrichten")}
              </button>
            </div>
          )}
          {tasks.length > 4 && (
            <button
              className="text-button activity-more"
              onClick={() => go("tasks")}
            >
              {tr("Alle Aufträge")}
              <ArrowRight size={15} />
            </button>
          )}
        </section>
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
        <div className="dashboard-composer">
          {children}
          <p>{tr("Aufträge laufen weiter, wenn du den Browser schließt.")}</p>
        </div>
      </div>
    </>
  );
}
