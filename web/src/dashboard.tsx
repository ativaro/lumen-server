import { tr, locale } from "./i18n";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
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
  Server,
  ShieldCheck,
  Bell,
  MessageCircle,
  Sun,
  Moon,
  Volume2,
} from "lucide-react";
import { api, type Task } from "./api";
import { AppIcon } from "./app-icon";
import about from "../../server/lumen_about.json";
import { LumenHalo } from "./lumen-halo";
import "./today.css";
import {Observations} from './observations';
import type { NoticeDraft } from "./notifications";
import { WatchDay, WatchSetup, type OverviewKind, type useOverviews } from "./day-watch";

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
  attention,
  plan,
  discuss,
  onDirty,
  openProject,
  focusObservation,
  openNote,
  connected,
  workerReady,
  go,
  children,
}: {
  attention: ReactNode;
  plan:(text:string)=>void;
  discuss:(draft:NoticeDraft)=>unknown;
  onDirty:(value:boolean)=>void;
  openProject:(id:string)=>void;
  focusObservation?:string;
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
  const [section,setSection]=useState(()=>new URLSearchParams(location.search).has('observation')||new URLSearchParams(location.search).has('observe_proposal')?'attention':'today');
  useEffect(()=>{if(focusObservation)setSection('attention')},[focusObservation]);
  const [attentionDirty,setAttentionDirty]=useState(false);
  const attentionChanged=useCallback((value:boolean)=>{setAttentionDirty(value);onDirty(value)},[onDirty]);
  const views=[['today','Mein Tag'],['watch','Lumen bleibt dran'],['attention','Mitdenken']] as const;
  function showSection(value:string){if(attentionDirty&&!confirm(tr("Ungespeichertes Thema verwerfen?")))return;setAttentionDirty(false);onDirty(false);setSection(value)}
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
        {views.map(([key,label])=><button key={key} type="button" aria-current={section===key?'page':undefined} onClick={()=>showSection(key)}>{tr(label)}</button>)}
      </nav>
      <div className="today-main">
      <header className="today-heading">
        <div><span className="crumb">{tr("Heute")} · {new Date().toLocaleDateString(locale(), {weekday:"long",day:"numeric",month:"long"})}</span>
          <h1>{tr(views.find(([key])=>key===section)?.[1] ?? "Mein Tag")}</h1></div>
      </header>
      {section==='attention'?<Observations initialId={focusObservation} onDirty={attentionChanged} openProject={openProject} plan={plan}/>:section==='watch'?<WatchSetup/>:<>
      <WatchDay discuss={discuss} open={()=>showSection('watch')} overview={overviews=><Overview discuss={discuss} overviews={overviews}/>}/>
      <div className="today-presence"><LumenHalo/><div><strong>{tr("Mitdenken")}</strong>
        <p>{tr("Ergebnisse aus deinen freigegebenen Themen. Erlaubte Arbeit läuft auch weiter, wenn du Lumen schließt.")}</p>
        <small>{!connected?tr("Verbindung unterbrochen. Angezeigte Ergebnisse können veraltet sein."):workerReady?tr("Mit deinem Server verbunden"):tr("Der Auftragsdienst ist gerade nicht bereit.")}</small></div></div>
      {attention}
      <section className="today-conversations"><Heading title={tr("Mit Lumen weiterdenken")} link={tr("Gespräche öffnen")} action={()=>go("conversations")}/>{children}</section>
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

/** Heute → Mein Tag: the latest Morgen- or Abendüberblick and switching each on at a chosen time.
 * They are prepared routines of the Routinen page; Lumen writes them under its skill lumen-overview. */
function Overview({ discuss, overviews }: { discuss: (draft: NoticeDraft) => unknown; overviews: ReturnType<typeof useOverviews> }) {
  const [pick, setPick] = useState<OverviewKind | null>(null);
  const [editing, setEditing] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const { morning, evening } = overviews;
  if (morning.routine === undefined) return null;
  // The newer of the two is shown first; Morgen | Abend switches.
  const kind = pick ?? ((evening.routine?.notice?.updated ?? "") > (morning.routine?.notice?.updated ?? "") ? "evening_overview" : "morning_overview");
  const { routine, at, setAt, simple, saved, on, save, name } = kind === "evening_overview" ? evening : morning;
  const run = (work: () => Promise<unknown>) => {
    setBusy(true); setError("");
    void work().then(() => setEditing(false))
      .catch(e => setError(e instanceof Error ? e.message : String(e))).finally(() => setBusy(false));
  };
  const notice = routine?.notice;
  const lines = (notice?.body ?? "").split(/\n+/).map(line => line.trim()).filter(Boolean);
  const stamp = (time: string) => new Date(time).toLocaleString(locale(), { weekday: "long", hour: "2-digit", minute: "2-digit" });
  const Icon = kind === "evening_overview" ? Moon : Sun;
  return (
    <section className="morning-overview" aria-labelledby="morning-overview-title">
      <header><Icon size={18} aria-hidden="true"/><h2 id="morning-overview-title">{tr(name)}{on && saved ? " · " + saved : ""}</h2>
        {on && notice && !editing && <small>{stamp(notice.updated)}</small>}
        <div className="watch-seg overview-pick" role="group" aria-label={tr("Überblick wählen")}>
          {([["morning_overview", "Morgen"], ["evening_overview", "Abend"]] as const).map(([value, label]) =>
            <button key={value} type="button" aria-pressed={kind === value} disabled={busy} onClick={() => { setPick(value); setEditing(false); setError(""); }}>{tr(label)}</button>)}
        </div></header>
      {on && !editing ? <>
        {notice ? <ul>{lines.map((line, i) => <li key={i}>{line}</li>)}</ul>
          : <p className="muted">{tr("Eingeschaltet. Der erste Überblick kommt")} {routine?.next_run ? stamp(routine.next_run) : ""}.</p>}
        <div className="morning-actions">
          {notice && <button type="button" className="secondary" disabled={busy} onClick={() => run(async () => { await discuss(await api<NoticeDraft>("/notifications/" + notice.id + "/context")); })}>
            <MessageCircle size={16} aria-hidden="true"/>{tr("Mit Lumen besprechen")}</button>}
          {notice && <ReadAloud key={notice.id + notice.updated} text={lines.join("\n")}/>}
          {simple && <button type="button" className="secondary" disabled={busy} onClick={() => setEditing(true)}>{tr("Uhrzeit ändern")}</button>}
        </div>
      </> : <>
        <p>{tr(routine && !editing ? (kind === "evening_overview" ? "Der Abendüberblick ist ausgeschaltet." : "Der Morgenüberblick ist ausgeschaltet.")
          : kind === "evening_overview" ? "Jeden Abend vor deiner Ruhezeit schreibt Lumen dir in wenigen Sätzen, was heute erledigt wurde, was offen bleibt, was morgen ansteht und was deine Entscheidung braucht. Lumen liest dafür nur und ändert nichts."
          : "Jeden Morgen schreibt Lumen dir in wenigen Sätzen, was heute ansteht und was seit dem letzten Überblick neu ist. Lumen liest dafür nur und ändert nichts.")}</p>
        <div className="morning-actions">
          {simple ? <label>{tr("Uhrzeit")}<input type="time" required value={at} disabled={busy} onChange={event => setAt(event.target.value)}/></label>
            : <span className="muted">{tr("Eigener Zeitplan unter Routinen")}</span>}
          <button type="button" className="primary" disabled={busy || !/^\d\d:\d\d$/.test(at)} onClick={() => run(() => save(true))}>{tr(on ? "Speichern" : "Einschalten")}</button>
          {editing && <button type="button" className="secondary" disabled={busy} onClick={() => setEditing(false)}>{tr("Abbrechen")}</button>}
          {editing && on && <button type="button" className="secondary" disabled={busy} onClick={() => run(() => save(false))}>{tr("Ausschalten")}</button>}
        </div>
      </>}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}

/** „Vorlesen“: only on the person's click, the shown text goes to the local voice of the server
 * (`POST /api/media/speak`, docs/voice-contract.md); the WAV plays with the browser's controls. */
function ReadAloud({ text }: { text: string }) {
  const [phase, setPhase] = useState<"idle" | "preparing" | "ready">("idle"), [error, setError] = useState("");
  const [url, setUrl] = useState(""), job = useRef(""), stopped = useRef(false), player = useRef<HTMLAudioElement>(null);
  useEffect(() => () => { stopped.current = true; if (job.current) void api("/tasks/" + job.current + "/cancel", {}).catch(() => {}); }, []);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  const start = async () => {
    setPhase("preparing"); setError(""); stopped.current = false;
    try {
      const voice = await api<{ ready: boolean; resources: boolean }>("/voice/status");
      if (!voice.ready || !voice.resources) throw Error(tr("Vorlesen braucht die lokale Stimme. Die Serververwaltung installiert sie einmalig im Audio Studio unter „Text vertonen“."));
      let task = await api<Task>("/media/speak", { text, language: locale().slice(0, 2), idempotency_key: crypto.randomUUID() });
      job.current = task.id;
      const begun = Date.now();
      while (["queued", "running"].includes(task.state)) {
        if (stopped.current) return;
        if (Date.now() - begun > 15 * 60 * 1000) throw Error(tr("Das Vorlesen hat zu lange gedauert. Bitte unter Aufträge prüfen."));
        await new Promise(resolve => setTimeout(resolve, 1000));
        task = await api<Task>("/tasks/" + task.id);
      }
      job.current = "";
      if (task.state !== "completed" || !task.artifact_id) throw Error(tr(task.error || "Das Vorlesen ist nicht gelungen. Bitte unter Aufträge prüfen."));
      const response = await fetch("/api/files/" + task.artifact_id + "/content");
      if (!response.ok) throw Error(tr("Die Sprachausgabe konnte nicht geladen werden."));
      const blob = await response.blob();
      if (stopped.current) return;
      setUrl(URL.createObjectURL(new Blob([blob], { type: "audio/wav" })));
      setPhase("ready");
      // The click asked for it; a browser that still holds it back leaves the play button.
      requestAnimationFrame(() => void player.current?.play().catch(() => {}));
    } catch (e) {
      if (!stopped.current) { setError(e instanceof Error ? e.message : String(e)); setPhase("idle"); }
    }
  };
  const stop = () => {
    stopped.current = true; setPhase("idle");
    if (job.current) void api("/tasks/" + job.current + "/cancel", {}).catch(() => {});
    job.current = "";
  };
  return <>
    {phase === "idle" && <button type="button" className="secondary" onClick={() => void start()}><Volume2 size={16} aria-hidden="true"/>{tr("Vorlesen")}</button>}
    {phase === "preparing" && <><span className="muted" role="status">{tr("Lumen bereitet das Vorlesen vor …")}</span>
      <button type="button" className="secondary" onClick={stop}>{tr("Abbrechen")}</button></>}
    {phase === "ready" && <audio ref={player} className="overview-audio" controls src={url} aria-label={tr("Vorlesen")}/>}
    {error && <p role="alert" className="overview-error">{error}</p>}
  </>;
}
