import { useEffect, useRef, useState } from "react";
import { ArchiveRestore, ArrowLeft, ArrowRight, Bookmark, BookmarkCheck, Check, ChevronLeft, ChevronRight, Copy, Info, KeyRound, LockKeyhole, Monitor, Plus, RefreshCw, RotateCcw, Search, ShieldCheck, X } from "lucide-react";
import { locale, tr, storageName } from "./i18n";
import { api } from "./api";
import { Empty, PageTitle } from "./ui";
import "./backups.css";
import { backupEntry } from "./backup-link";

type Device = {
  id: string; name: string; kind?: string; can_restore: boolean; revoked: boolean;
  backup_disposition: string; last_backup: string | null; last_check: string | null;
  last_restore: string | null; backup_state: string; backup_operation: string; backup_error: string;
};
type Snapshot = {
  device_id: string; device_name: string; snapshot_id: string; captured_at: string; reporter_name?: string | null;
  logical_bytes: number | null; files: number | null; checked_at: string | null; pinned: boolean; label: string;
};
type Grant = { id: string; source_device: string; target_device: string; expires: string; revoked: boolean };
type Overview = {
  devices: { id: string; name: string; kind?: string; revoked: boolean; backup_disposition: string; last_backup: string | null;
    last_check: string | null; last_restore: string | null; snapshot_count: number; stored_bytes: number | null }[];
  months: { month: string; count: number }[];
  history: { run: string; device_id: string; device_name: string; target_name: string | null;
    operation: string; state: string; reporting_stale: boolean; full_check: boolean; started: string; updated: string }[];
  quota_per_device: number; deletion_protected: boolean;
};
type Catalogue = { items: Snapshot[]; total: number; offset: number; limit: number };
type Retention = { total: number; kept: number; pinned: number; removed: number;
  candidates: { snapshot_id: string; captured_at: string; reporter_name?: string | null; label: string }[]; read_only: boolean };
const size = (value: number | null | undefined) => {
  if (value == null) return tr("Noch nicht ermittelt");
  const power = Math.min(4, Math.max(0, Math.floor(Math.log(Math.max(1, value)) / Math.log(1024))));
  return new Intl.NumberFormat(locale(), { maximumFractionDigits: power ? 1 : 0 }).format(value / 1024 ** power) + " " + ["B", "KiB", "MiB", "GiB", "TiB"][power];
};
const date = (value: string | null) => value ? new Date(value).toLocaleString(locale(), { timeZone: "UTC", day: "2-digit", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit" }) : tr("Noch nicht gemeldet");
const monthLabel = (value: string) => new Date(value + "-01T12:00:00Z").toLocaleDateString(locale(), { month: "long", year: "numeric", timeZone: "UTC" });
const count = (value:number) => value.toLocaleString(locale());
const counted = (value:number, one:string, many:string) => value===1?tr(one):count(value)+" "+tr(many);
const views = [["library", "Sicherungsstände"], ["storage", "Speicher & Aufbewahrung"], ["history", "Wiederherstellungen"]] as const;
const operation: Record<string, string> = { backup: "Sicherung", check: "Prüfung", restore: "Wiederherstellung" };
const states: Record<string, string> = { running: "Läuft", completed: "Abgeschlossen", failed: "Fehlgeschlagen", cancelled: "Abgebrochen", interrupted: "Verbindung unterbrochen", idle: "Bereit" };
const errors: Record<string, string> = { quota: "Speichergrenze erreicht", storage: "Speicherdienst meldet einen Fehler", unavailable: "Sicherungsdienst nicht erreichbar", client: "Auf dem Desktop fehlgeschlagen – Details in Vault" };

export function Backups({ action, embedded = false }: { embedded?: boolean; action: (fn: () => Promise<void>) => void }) {
  const [entry] = useState(() => backupEntry(location.search));
  const pendingEntry = useRef(entry);
  const [overview, setOverview] = useState<Overview | null>(null), [devices, setDevices] = useState<Device[]>([]), [grants, setGrants] = useState<Grant[]>([]);
  const [catalogue, setCatalogue] = useState<Catalogue | null>(null), [selected, setSelected] = useState("");
  const [filter, setFilter] = useState({ device: entry?.device || new URLSearchParams(location.search).get("source") || "", query: entry?.snapshot || "", month: "", status: "", offset: 0, oldest: false });
  const [tab, setTab] = useState("library"), [revision, setRevision] = useState(0), [error, setError] = useState(""), [listError, setListError] = useState(""), [loading, setLoading] = useState(true);
  const [usage, setUsage] = useState<Record<string, number>>({}), [usageError, setUsageError] = useState<Record<string, string>>({});
  const [message, setMessage] = useState(""), [label, setLabel] = useState("");
  const [dialog, setDialog] = useState<"restore" | "new" | "health" | "retention" | null>(null), [source, setSource] = useState("");
  const [restoreSnapshot, setRestoreSnapshot] = useState<Snapshot | null>(null), [target, setTarget] = useState(""), [mode, setMode] = useState("files"), [step, setStep] = useState(1), [confirmed, setConfirmed] = useState(false), [busy, setBusy] = useState(false);
  const [plan, setPlan] = useState({ device: "", days: 30, weeks: 12, months: 12 }), [retention, setRetention] = useState<Retention | null>(null);
  const modal = useRef<HTMLDialogElement>(null);
  const reload = () => setRevision(value => value + 1);
  const setFilters = (values: Partial<typeof filter>) => setFilter(current => ({ ...current, ...values, offset: 0 }));
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    Promise.all([api<Overview>("/backups/overview", undefined, undefined, controller.signal), api<Device[]>("/backups/devices", undefined, undefined, controller.signal), api<Grant[]>("/backups/recovery", undefined, undefined, controller.signal)])
      .then(([o, d, g]) => { setOverview(o); setDevices(d); setGrants(g); setPlan(current => ({ ...current, device: current.device || o.devices.find(item => item.snapshot_count > 0)?.id || o.devices[0]?.id || "" })); })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    let polling = false;
    const timer = setInterval(async () => {
      if (polling || document.visibilityState === "hidden" || modal.current?.open) return;
      polling = true;
      try { const [o, d, g] = await Promise.all([api<Overview>("/backups/overview",undefined,undefined,controller.signal),api<Device[]>("/backups/devices",undefined,undefined,controller.signal),api<Grant[]>("/backups/recovery",undefined,undefined,controller.signal)]); setOverview(o); setDevices(d); setGrants(g); }
      catch (e) { if (!controller.signal.aborted) setError(e instanceof Error ? e.message : tr("Status nicht erreichbar.")); }
      finally { polling = false; }
    },10000);
    return () => { clearInterval(timer); controller.abort(); };
  }, [revision]);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setListError("");
    const timer = setTimeout(() => {
      const query = new URLSearchParams({ limit: "6", offset: String(filter.offset), query: filter.query, oldest: String(filter.oldest) });
      if (filter.device) query.set("device", filter.device);
      if (filter.status === "pinned") query.set("pinned", "true");
      if (filter.status === "checked" || filter.status === "pending") query.set("checked", String(filter.status === "checked"));
      if (filter.month) { const first = new Date(filter.month + "-01T00:00:00Z"); query.set("after", first.toISOString()); first.setUTCMonth(first.getUTCMonth() + 1); query.set("before", first.toISOString()); }
      api<Catalogue>("/backups/catalogue?" + query, undefined, undefined, controller.signal)
        .then(result => { if (result.total && filter.offset >= result.total) { setFilter(current => ({ ...current, offset: Math.floor((result.total - 1) / 6) * 6 })); return; } setCatalogue(result); setSelected(current => result.items.some(item => `${item.device_id}/${item.snapshot_id}` === current) ? current : result.items[0] ? `${result.items[0].device_id}/${result.items[0].snapshot_id}` : ""); })
        .catch(e => { if (!controller.signal.aborted) { setCatalogue(null); setListError(e.message); } })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 180);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [filter, revision]);
  const usageTargets = overview?.devices.filter(item => item.stored_bytes === null && item.kind !== "mobile").map(item=>item.id).sort().join(",") || "";
  useEffect(() => {
    if (!overview) return;
    const controller = new AbortController();
    const missing = overview.devices.filter(item => item.stored_bytes === null && item.kind !== "mobile");
    setUsage(current => { const value = { ...current }; for (const item of missing) delete value[item.id]; return value; });
    setUsageError(current => { const value = { ...current }; for (const item of missing) delete value[item.id]; return value; });
    let next = 0;
    const worker = async () => {
      while (next < missing.length && !controller.signal.aborted) {
        const item = missing[next++];
        try { const result = await api<{ stored_bytes: number }>(`/backups/${item.id}/usage`, undefined, undefined, controller.signal); setUsage(current => ({ ...current, [item.id]: result.stored_bytes })); setUsageError(current => { const value = { ...current }; delete value[item.id]; return value; }); }
        catch (e) { if (!controller.signal.aborted) setUsageError(current => ({ ...current, [item.id]: e instanceof Error ? e.message : tr("Nicht ermittelbar") })); }
      }
    };
    void worker(); void worker();
    return () => controller.abort();
  }, [usageTargets, revision]);
  const point = catalogue?.items.find(item => `${item.device_id}/${item.snapshot_id}` === selected) || null;
  useEffect(() => { setLabel(point?.label || ""); }, [point?.device_id, point?.snapshot_id, point?.label]);
  useEffect(() => { if (dialog && !modal.current?.open) modal.current?.showModal(); else if (!dialog && modal.current?.open) modal.current.close(); }, [dialog]);
  useEffect(() => { if (dialog === "restore") modal.current?.querySelector<HTMLButtonElement>("button")?.focus(); }, [step, dialog]);
  const active = grants.filter(item => !item.revoked && Date.parse(item.expires) > Date.now());
  const bytes = (item: Overview["devices"][number]) => item.stored_bytes ?? usage[item.id] ?? null;
  const repositoryDevices = overview?.devices.filter(item => item.kind !== "mobile" && (item.snapshot_count || item.last_backup || bytes(item) !== 0)) || [];
  const anyUsageKnown = repositoryDevices.some(item => bytes(item) !== null);
  const totalBytes = repositoryDevices.reduce((total, item) => total + (bytes(item) || 0), 0);
  const completeUsage = repositoryDevices.every(item => bytes(item) !== null);
  const totalPoints = overview?.months.reduce((total, item) => total + item.count, 0) || 0;
  const lastCheck = devices.map(item => item.last_check).filter((value): value is string => !!value).sort().at(-1) || null;
  const uncatalogued = devices.filter(item => item.kind !== "mobile" && item.backup_disposition !== "delete"
    && repositoryDevices.some(entry=>entry.id===item.id) && !overview?.devices.find(entry=>entry.id===item.id)?.snapshot_count && (!filter.device || item.id===filter.device)
    && (!filter.query || item.name.toLocaleLowerCase(locale()).includes(filter.query.toLocaleLowerCase(locale()))));
  const missingDetails = !totalPoints || !!filter.device && uncatalogued.length > 0;
  const attention = devices.filter(item=>!item.revoked && (item.backup_error || ["failed","interrupted"].includes(item.backup_state))).length;
  const sourceDevice = devices.find(item => item.id === source);
  const targets = devices.filter(item => item.can_restore && !item.revoked && item.kind !== "mobile");
  const close = () => { if (!busy) setDialog(null); };
  const openRestore = (device: string, snapshot: Snapshot | null = null) => { setSource(device); setRestoreSnapshot(snapshot); setTarget(""); setMode("files"); setStep(1); setConfirmed(false); setMessage(""); setDialog("restore"); };
  useEffect(() => {
    const requested = pendingEntry.current;
    if (!requested || !catalogue || loading || !overview) return;
    pendingEntry.current = null;
    const snapshot = catalogue.items.find(item => item.device_id === requested.device && item.snapshot_id === requested.snapshot);
    if (!snapshot || !devices.some(item => item.id === requested.device)) {
      setSelected(""); setMessage(tr("Der angeforderte Sicherungsstand ist nicht mehr verfügbar oder freigegeben.")); return;
    }
    setSelected(`${snapshot.device_id}/${snapshot.snapshot_id}`);
    if (requested.preview) openRestore(snapshot.device_id, snapshot);
  }, [catalogue, loading, overview, devices]);
  const mark = (pinned: boolean) => {
    if (!point) return;
    action(async () => { await api(`/backups/${point.device_id}/snapshots/${point.snapshot_id}/mark`, { pinned, label }); setMessage(tr(pinned === point.pinned ? "Name für den Sicherungsstand gespeichert." : pinned ? "Wichtiger Stand gespeichert. Die Markierung bleibt beim Aktualisieren erhalten." : "Markierung entfernt.")); setFilter(current=>({...current})); });
  };
  const prepareRestore = async () => {
    if (!sourceDevice || !target || !confirmed || busy) return;
    setBusy(true);
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 20000);
    try {
      if (target !== source) { await api(`/backups/${source}/recovery`, { target_device: target }, undefined, controller.signal); reload(); }
      setStep(4);
    } catch (e) { setMessage(controller.signal.aborted ? tr("Der Ausgang der Freigabe ist noch unklar. Prüfe die aktiven Freigaben im Verlauf, bevor du es erneut versuchst.") : e instanceof Error ? e.message : tr("Freigabe fehlgeschlagen.")); if (controller.signal.aborted) reload(); }
    finally { clearTimeout(timer); setBusy(false); }
  };
  const previewRetention = async () => {
    setBusy(true); setRetention(null); setDialog("retention"); setMessage("");
    try { setRetention(await api<Retention>(`/backups/${plan.device}/retention-preview?days=${plan.days}&weeks=${plan.weeks}&months=${plan.months}`)); }
    catch (e) { setMessage(e instanceof Error ? e.message : tr("Vorschau fehlgeschlagen.")); }
    finally { setBusy(false); }
  };
  return <div className="backup-library-page">
    {!embedded && <PageTitle eyebrow={tr("DEINE GERÄTE · SICHER GESPEICHERT")} title={tr("Lumen Sicherungen")}>
<button className="secondary" onClick={reload}>
<RefreshCw size={16}/>{tr("Aktualisieren")}</button>
<button className="primary" onClick={() => { setMessage(""); setDialog("new"); }}>
<Plus size={16}/>{tr("Sicherung erstellen")}</button>
</PageTitle>}
    {embedded && <div className="bl-embedded-actions">
<button className="secondary" onClick={reload}>
<RefreshCw size={16}/>{tr("Aktualisieren")}</button>
<button className="primary" onClick={() => { setMessage(""); setDialog("new"); }}>
<Plus size={16}/>{tr("Sicherung erstellen")}</button>
</div>}
    {error && <p role="alert">{error} <button className="secondary" onClick={reload}>{tr("Erneut versuchen")}</button>
</p>}
    <section className="bl-overview" aria-label={tr("Speicher und Prüfstatus")}>
      <div className="bl-capacity">
<div className="bl-row bl-between">
<span className="bl-muted">{tr("Sicherungen auf Lumen Server")}</span>
<span className="bl-pill">
<LockKeyhole size={14}/>{tr("Verschlüsselt")}</span>
</div>
<div className="bl-number">{!overview ? tr("Wird geladen …") : repositoryDevices.length && !anyUsageKnown ? tr("Wird ermittelt …") : size(totalBytes)}{!completeUsage && <small>{tr("teilweise erfasst")}</small>}</div>
        <div className="bl-meter" role="img" aria-label={tr("Verteilung des erfassten Speichers auf die Geräte")}>{repositoryDevices.map((item, index) => <span key={item.id} style={{ width: `${totalBytes ? (bytes(item) || 0) / totalBytes * 100 : 0}%`, opacity: 1 - index % 3 * .22 }}/>)}</div>
        <div className="bl-row bl-between bl-meta">
<span>{counted(repositoryDevices.length,"1 Gerätesicherung","Gerätesicherungen")}</span>
<span>{overview && <>{tr("Limit je Gerät:")} {size(overview.quota_per_device)}</>}</span>
</div>
<button className="bl-link" onClick={() => setTab("storage")}>{tr("Verbrauch & Aufbewahrung ansehen")}<ArrowRight size={14}/>
</button>
      </div>
<div className="bl-health">
<h2>
<ShieldCheck size={18}/>{tr("Sicherungen und Prüfungen getrennt im Blick")}</h2>
<dl>
<dt>{tr("Erfasste Sicherungsstände")}</dt>
<dd>{count(totalPoints)}</dd>
<dt>{tr("Letzte vollständige Prüfung")}</dt>
<dd>{date(lastCheck)}</dd>
<dt>{tr("Schlüssel")}</dt>
<dd>{tr("Bleibt auf deinen Geräten")}</dd>
</dl>
<button className="bl-link" onClick={() => { setMessage(""); setDialog("health"); }}>{attention ? `${attention} ${tr("Geräte mit Hinweisen")}` : tr("Prüfstatus aller Geräte")}<ChevronRight size={14}/>
</button>
</div>
    </section>
    <div className="bl-tabs" role="tablist" aria-label={tr("Sicherungsansichten")} onKeyDown={event=>{
      if (event.altKey || event.ctrlKey || event.metaKey || !["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
      const index=views.findIndex(([id])=>id===tab), next=event.key==="Home"?0:event.key==="End"?views.length-1:(index+(event.key==="ArrowRight"?1:-1)+views.length)%views.length;
      event.preventDefault(); setTab(views[next][0]); document.getElementById("bl-tab-"+views[next][0])?.focus();
    }}>{views.map(([id, name]) => <button key={id} id={`bl-tab-${id}`} role="tab" tabIndex={tab === id ? 0 : -1} aria-selected={tab === id} aria-controls={`bl-view-${id}`} onClick={() => setTab(id)}>{tr(name)}</button>)}</div>
    <section id="bl-view-library" role="tabpanel" aria-labelledby="bl-tab-library" hidden={tab !== "library"}>
      <div className="bl-months">
<button aria-pressed={!filter.month} onClick={() => setFilters({ month: "" })}>{tr("Alle Stände")}<small>{counted(totalPoints,"1 Stand","Stände")}</small>
</button>{overview?.months.slice(0, 5).map(item => <button key={item.month} aria-pressed={filter.month === item.month} onClick={() => setFilters({ month: item.month })}>{monthLabel(item.month)}<small>{counted(item.count,"1 Stand","Stände")}</small>
</button>)}</div>
      <div className="bl-filters">
<label className="bl-search">
<Search size={16}/>
<input type="search" aria-label={tr("Sicherungen durchsuchen")} placeholder={tr("Gerät, Datum oder Markierung suchen …")} value={filter.query} onChange={event => setFilters({ query: event.target.value })}/>
</label>
<select aria-label={tr("Gerät filtern")} value={filter.device} onChange={event => setFilters({ device: event.target.value })}>
<option value="">{tr("Alle Geräte")}</option>{devices.map(item => <option key={item.id} value={item.id}>{item.name}{item.revoked ? tr(" · getrennt") : ""}</option>)}</select>
<select aria-label={tr("Status filtern")} value={filter.status} onChange={event => setFilters({ status: event.target.value })}>
<option value="">{tr("Alle Stände")}</option>
<option value="pinned">{tr("Wichtige Stände")}</option>
<option value="checked">{tr("Vollständig geprüft")}</option>
<option value="pending">{tr("Prüfung offen")}</option>
</select>{(overview?.months.length || 0) > 5 && <select aria-label={tr("Älteren Monat wählen")} value={filter.month} onChange={event => setFilters({ month: event.target.value })}>
<option value="">{tr("Alle Monate")}</option>{overview?.months.map(item => <option key={item.month} value={item.month}>{monthLabel(item.month)}</option>)}</select>}</div>
      {listError && <p role="alert">{listError}</p>}
      <div className="bl-library" aria-busy={loading}>
<div>
<div className="bl-list-head">
<span role="status">{loading ? tr("Sicherungen werden geladen …") : counted(catalogue?.total||0,"1 Sicherungsstand","Sicherungsstände")}</span>
<button className="bl-link" onClick={() => setFilters({ oldest: !filter.oldest })}>{tr(filter.oldest ? "Älteste zuerst" : "Neueste zuerst")}</button>
</div>
        {!loading && catalogue?.items.map(item => <button className="bl-snapshot" key={`${item.device_id}/${item.snapshot_id}`} aria-pressed={selected === `${item.device_id}/${item.snapshot_id}`} onClick={() => setSelected(`${item.device_id}/${item.snapshot_id}`)}>
<span className="bl-item-icon">{item.pinned ? <Bookmark size={19}/> : <Monitor size={19}/>}</span>
<span>
<strong>{item.label || date(item.captured_at)}</strong>
<small>{item.device_name}{item.label ? ` · ${date(item.captured_at)}` : ""}</small>
</span>
<span className="bl-item-end">{size(item.logical_bytes)}<small>{tr(item.checked_at ? "Geprüft" : "Prüfung offen")}</small>
</span>
</button>)}
        {!loading && catalogue?.total === 0 && <Empty icon={ArchiveRestore} title={tr(missingDetails ? "Noch keine Standdetails gemeldet" : "Keine passenden Sicherungen")} text={tr(missingDetails ? "Öffne die Standliste in Lumen Vault auf dem Quellgerät oder einem freigegebenen Wiederherstellungsgerät. Danach erscheint der Katalog hier." : "Ändere die Suche oder setze die Filter zurück.")}/>}
        {!loading && catalogue?.total === 0 && totalPoints > 0 && <button className="secondary" onClick={() => setFilters({ query: "", month: "", status: "", device: "" })}>{tr("Filter zurücksetzen")}</button>}
        {!loading && uncatalogued.length > 0 && <h3 className="bl-history-heading">{tr("Geräte ohne Standdetails")}</h3>}
        {!loading && uncatalogued.map(item => <div className="bl-legacy" key={item.id}>
<Monitor size={18}/>
<span>
<strong>{item.name}</strong>
<small>{tr("Letzte Sicherung:")} {date(item.last_backup)}</small>
</span>
<button className="secondary" onClick={() => openRestore(item.id)}>{tr("Wiederherstellen …")}</button>
</div>)}
        <div className="bl-pagination">
<span>{catalogue?.total ? `${count(filter.offset+1)}–${count(Math.min(filter.offset+6,catalogue.total))} ${tr("von")} ${count(catalogue.total)}` : ""}</span>
<div className="bl-row">
<button className="secondary" aria-label={tr("Vorherige Sicherungen")} disabled={loading || !filter.offset} onClick={() => setFilter(current => ({ ...current, offset: Math.max(0, current.offset - 6) }))}>
<ChevronLeft size={16}/>
</button>
<button className="secondary" disabled={loading || !catalogue || filter.offset + 6 >= catalogue.total} onClick={() => setFilter(current => ({ ...current, offset: current.offset + 6 }))}>{tr("Weitere")}<ChevronRight size={16}/>
</button>
</div>
</div>
      </div>
<aside className="bl-detail" aria-label={tr("Ausgewählter Sicherungsstand")}>{point && !loading ? <>
<span className="bl-eyebrow">{tr("Ausgewählter Stand")}</span>
<h2>{point.label || date(point.captured_at)}</h2>
<span className="bl-muted">{point.device_name}</span>
<dl>
<dt>{tr("Daten in diesem Stand")}</dt>
<dd>{size(point.logical_bytes)}</dd>
<dt>{tr("Dateien")}</dt>
<dd>{point.files?.toLocaleString(locale()) ?? tr("Nicht gemeldet")}</dd>
<dt>{tr("Katalog gemeldet von")}</dt>
<dd>{point.reporter_name || tr("Nicht gemeldet")}</dd>
<dt>{tr("Vollständig geprüft")}</dt>
<dd>{date(point.checked_at)}</dd>
</dl>
<div className="bl-detail-section">
<h3>{tr("Was ist enthalten?")}</h3>
<p className="bl-muted">{tr("Dateien und Ordner werden auf dem Zielgerät in Lumen Vault mit deinem Sicherungsschlüssel geöffnet.")}</p>
<button className="primary" onClick={() => openRestore(point.device_id, point)}>
<RotateCcw size={16}/>{tr("Wiederherstellen …")}</button>
</div>
<div className="bl-detail-section">
<button className="secondary" aria-pressed={point.pinned} onClick={() => mark(!point.pinned)}>{point.pinned ? <BookmarkCheck size={16}/> : <Bookmark size={16}/>}{tr(point.pinned ? "Wichtig markiert" : "Als wichtig markieren")}</button>
<label className="bl-label">{tr("Name für diesen Stand")}<input maxLength={80} value={label} onChange={event => setLabel(event.target.value)} placeholder={tr("Zum Beispiel: Vor dem Update")}/>
</label>
<button className="secondary" onClick={() => mark(point.pinned)} disabled={label === point.label}>{tr("Name speichern")}</button>
<small className="bl-muted">{tr("Wichtige Stände bleiben in der Aufräumvorschau erhalten.")}</small>
</div>
</> : <p className="bl-muted">{tr(loading ? "Standdetails werden geladen …" : "Wähle einen Sicherungsstand.")}</p>}</aside>
</div>
    </section>
    <section id="bl-view-storage" role="tabpanel" aria-labelledby="bl-tab-storage" hidden={tab !== "storage"}>
<div className="bl-storage-grid">
<div>
<h2>{tr("Wo dein Speicher bleibt")}</h2>
<p className="bl-muted">{tr("Physisch gespeicherte, verschlüsselte Daten nach Gerät.")}</p>{repositoryDevices.map(item => <div className="bl-storage-item" key={item.id}>
<div className="bl-row bl-between">
<span>
<strong>{item.name}</strong>
<small>{counted(item.snapshot_count,"1 Stand","Stände")}{item.backup_disposition === "delete" ? tr(" · zur Löschung bestimmt") : item.revoked ? tr(" · Gerät getrennt") : ""}</small>
</span>
<strong>{size(bytes(item))}</strong>
</div>
<div className="bl-meter" role="img" aria-label={`${item.name}: ${size(bytes(item))}`}>
<span style={{ width: `${Math.min(100, (bytes(item) || 0) / (overview?.quota_per_device || 1) * 100)}%` }}/>
</div>{usageError[item.id] && <small role="status">{usageError[item.id]}</small>}</div>)}<details>
<summary>{tr("Warum ist die Summe der Stände größer als der Speicherverbrauch?")}</summary>
<p className="bl-muted">{tr("Unveränderte Daten werden innerhalb einer Sicherung gemeinsam verwendet. Die Datenmenge eines einzelnen Stands ist deshalb nicht sein zusätzlicher Platzbedarf. Freier Speicher lässt sich erst nach Prüfung gemeinsam verwendeter Daten berechnen.")}</p>
</details>
<div className="bl-storage-note">
<LockKeyhole size={18}/>
<div>
<h3>{tr("Löschschutz bleibt aktiv")}</h3>
<p className="bl-muted">{tr("Die Vorschau entfernt keine Sicherungen. Der bestehende Schutz vor Löschen und Überschreiben bleibt erhalten.")}</p>
</div>
</div>
</div>
<div className="bl-retention">
<h2>{tr("Dein Aufbewahrungsplan")}</h2>
<p className="bl-muted">{tr("Prüfe, welche Stände bei diesem Plan erhalten blieben.")}</p>
<label>{tr("Gerät")}<select value={plan.device} onChange={event => setPlan(current => ({ ...current, device: event.target.value }))}>{overview?.devices.filter(item => item.backup_disposition !== "delete" && item.kind !== "mobile").map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select>
</label>{([["days", "Tägliche Stände", [[14, "14 Tage"], [30, "30 Tage"], [60, "60 Tage"]]], ["weeks", "Wöchentliche Stände", [[0, "Keine"], [4, "4 Wochen"], [12, "12 Wochen"], [26, "26 Wochen"]]], ["months", "Monatliche Stände", [[0, "Keine"], [6, "6 Monate"], [12, "12 Monate"], [24, "24 Monate"]]]] as const).map(([key, title, options]) => <label key={key}>{tr(title)}<select value={plan[key]} onChange={event => setPlan(current => ({ ...current, [key]: Number(event.target.value) }))}>{options.map(([value, title]) => <option key={value} value={value}>{tr(title)}</option>)}</select>
</label>)}<p className="bl-muted">
<BookmarkCheck size={16}/>{tr("Wichtige und neueste Stände bleiben erhalten.")}</p>
<button className="secondary" disabled={!plan.device || busy} onClick={() => void previewRetention()}>{tr("Aufräumvorschau öffnen")}<ArrowRight size={16}/>
</button>
</div>
</div>
</section>
    <section id="bl-view-history" role="tabpanel" aria-labelledby="bl-tab-history" hidden={tab !== "history"}>
<h2>{tr("Wiederherstellungen und Prüfungen")}</h2>{overview?.history.length === 0 && <Empty icon={RotateCcw} title={tr("Noch kein Verlauf gemeldet")} text={tr("Künftige Sicherungen, Prüfungen und Wiederherstellungen erscheinen hier mit ihrem tatsächlichen Gerätestatus.")}/>} {overview?.history.map(item => <div key={item.run} className="bl-history-item">
<ShieldCheck size={18}/>
<span>
<strong>{tr(operation[item.operation] || item.operation)}{item.operation === "check" ? tr(item.full_check ? " · vollständig" : " · Struktur") : ""}</strong>
<small>{item.device_name}{item.target_name ? " → " + storageName(item.target_name) : ""} · {date(item.started)}</small>
<small>{tr("Letzte Meldung:")} {date(item.updated)}</small>
</span>
<span>{tr(item.reporting_stale ? "Keine aktuelle Statusmeldung" : states[item.state] || item.state)}</span>
</div>)}
      <h3 className="bl-history-heading">{tr("Aktive Wiederherstellungsfreigaben")}</h3>{!active.length && <p className="bl-muted">{tr("Keine aktiven Freigaben.")}</p>}{active.map(item => <div className="bl-history-item" key={item.id}>
<KeyRound size={18}/>
<span>
<strong>{devices.find(device => device.id === item.source_device)?.name} → {devices.find(device => device.id === item.target_device)?.name}</strong>
<small>{tr("Nur Wiederherstellung · bis")} {date(item.expires)}</small>
</span>
<button className="secondary" onClick={() => action(async () => { await api("/backups/recovery/" + item.id, undefined, "DELETE"); reload(); })}>{tr("Zugriff beenden")}</button>
</div>)}<p className="bl-muted bl-notice">
<Info size={16}/>{tr("Eine Freigabe ist keine abgeschlossene Wiederherstellung. Das Ergebnis wird vom ausführenden Gerät gemeldet.")}</p>
    </section>
    {message && !dialog && <p className="bl-notice" role="status">{message}</p>}<footer className="bl-footer">
<span>{tr("Schlüssel und Dateiinhalte bleiben auf deinen Geräten.")}</span>
<span>{tr("Zeitangaben: UTC · Standdetails vom Gerät gemeldet")}</span>
</footer>
    <dialog ref={modal} className="bl-dialog" aria-labelledby="bl-dialog-title" onCancel={event => { if (busy) event.preventDefault(); else setDialog(null); }} onClose={() => setDialog(null)}>
<div className="bl-dialog-head">
<div className="bl-row bl-between">
<span className="bl-eyebrow">{tr(dialog === "restore" ? "Wiederherstellung vorbereiten" : "Lumen Sicherungen")}</span>
<button className="secondary" aria-label={tr("Dialog schließen")} disabled={busy} onClick={close}>
<X size={16}/>
</button>
</div>
<h2 id="bl-dialog-title">{dialog === "restore" ? sourceDevice?.name : dialog === "retention" ? tr("Aufräumen mit Vorschau") : dialog === "health" ? tr("Prüfstatus deiner Geräte") : tr("Eine neue Sicherung erstellen")}</h2>{dialog === "restore" && step < 4 && <div className="bl-steps">{["Ziel & Zugriff", "Inhalt auswählen", "Prüfen & freigeben"].map((title, index) => <span key={title} aria-current={step === index + 1 ? "step" : undefined}>{index + 1} · {tr(title)}</span>)}</div>}</div>
      <div className="bl-dialog-body">
      {dialog === "restore" && <>
        {restoreSnapshot && <p className="bl-muted">{restoreSnapshot.label || date(restoreSnapshot.captured_at)}</p>}
        {step === 1 && <>
<h3>{tr("Wohin möchtest du wiederherstellen?")}</h3>
<label className="bl-label">{tr("Verbundenes Zielgerät")}<select value={target} onChange={event => setTarget(event.target.value)}>
<option value="">{tr("Desktop auswählen")}</option>{targets.map(item => <option key={item.id} value={item.id}>{item.name}{item.id === source ? tr(" · ursprüngliches Gerät") : ""}</option>)}</select>
</label>{!targets.length && <p>{tr("Verbinde zuerst einen Desktop unter Geräte.")}</p>}<p className="bl-notice">
<KeyRound size={17}/>{tr("Deinen Sicherungsschlüssel gibst du ausschließlich auf dem Zielgerät in Lumen Vault ein.")}</p>
<h3>{tr("Was möchtest du zurückholen?")}</h3>{[["files", "Einzelne Dateien oder Ordner", "Die genaue Auswahl erfolgt im entsperrten Vault auf dem Zielgerät."], ["all", "Den gesamten Sicherungsstand", "In einen neuen, separaten Wiederherstellungsordner."]].map(([value, title, description]) => <label className="bl-option" key={value}>
<input type="radio" name="restore-mode" checked={mode === value} onChange={() => setMode(value)}/>
<span>
<strong>{tr(title)}</strong>
<small>{tr(description)}</small>
</span>
</label>)}</>}
        {step === 2 && <>
<h3>{tr("In Lumen Vault auf dem Zielgerät fortsetzen")}</h3>
<ol className="bl-instructions">
<li>{tr("Sicherungen → Sicherung einrichten → Lumen Server → Wiederherstellen öffnen.")}</li>
<li>{tr("Die Sicherung des Quellgeräts wählen und mit deinem Sicherungsschlüssel öffnen.")}</li>
<li>{tr(mode === "files" ? "Den gewünschten Stand öffnen und Dateien oder Ordner auswählen." : "Den gewünschten Stand öffnen und den gesamten Inhalt auswählen.")}</li>
<li>{tr("Einen Zielordner wählen. Vault erstellt darin einen separaten Wiederherstellungsordner.")}</li>
</ol>{restoreSnapshot && <div className="bl-snapshot-reference">
<span>{tr("Gewählter Sicherungsstand")}</span>
<code>{restoreSnapshot.snapshot_id}</code>
<button className="secondary" onClick={() => { void navigator.clipboard.writeText(restoreSnapshot.snapshot_id).then(() => setMessage(tr("Sicherungs-ID kopiert."))).catch(() => setMessage(tr("Kopieren nicht verfügbar. Sicherungs-ID bitte markieren und kopieren."))); }}>
<Copy size={16}/>{tr("ID kopieren")}</button>
</div>}<p className="bl-muted">{tr("Die Webansicht erhält weder deinen Schlüssel noch eine Liste deiner Dateinhalte.")}</p>
</>}
        {step === 3 && <>
<h3>{tr("Stand und Ziel prüfen")}</h3>
<dl className="bl-summary">
<dt>{tr("Quelle")}</dt>
<dd>{sourceDevice?.name}</dd>
<dt>{tr("Stand")}</dt>
<dd>{restoreSnapshot ? date(restoreSnapshot.captured_at) : tr("Auf dem Zielgerät auswählen")}</dd>
<dt>{tr("Zielgerät")}</dt>
<dd>{devices.find(item => item.id === target)?.name}</dd>
<dt>{tr("Auswahl")}</dt>
<dd>{tr(mode === "files" ? "Dateien / Ordner in Vault" : "Gesamter Stand in Vault")}</dd>
<dt>{tr("Originaldateien")}</dt>
<dd>{tr("Bleiben erhalten")}</dd>
</dl>
<p className="bl-notice">{tr(target === source ? "Auf dem ursprünglichen Gerät ist keine zusätzliche Serverfreigabe nötig. Starte den Restore dort ausdrücklich in Vault." : "Das Zielgerät erhält für eine Stunde lesenden Zugriff auf die gesamte Gerätesicherung. Der gewählte Stand und die Dateiauswahl werden anschließend in Vault geöffnet.")}</p>
<label className="bl-check">
<input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)}/>
<span>{tr("Ich habe Sicherungsstand, Zielgerät und Zugriff geprüft.")}</span>
</label>
</>}
        {step === 4 && <>
<div className="bl-result-icon">
<Check size={24}/>
</div>
<h3>{tr(target === source ? "Auf dem Quellgerät bereit" : "Zugriff für eine Stunde freigegeben")}</h3>
<p>{tr("Öffne jetzt Lumen Vault auf dem Zielgerät und führe die Wiederherstellung dort aus.")}</p>
<p className="bl-muted">{tr("Es wurde noch keine Datei wiederhergestellt. Vorhandene Dateien werden beim Restore in einen separaten Ordner nicht überschrieben.")}</p>{restoreSnapshot && <div className="bl-snapshot-reference">
<span>{tr("Sicherungs-ID")}</span>
<code>{restoreSnapshot.snapshot_id}</code>
</div>}</>}
      </>}
      {dialog === "new" && <>
<h3>{tr("Auf dem Quellgerät in Lumen Vault starten")}</h3>
<p>{tr("Öffne Lumen Vault → Sicherungen. Wähle deinen Sicherungsplan und „Jetzt sichern“. Für ein neues Gerät hilft „Sicherung einrichten“ bei Quellen, Schlüssel und Serverziel.")}</p>
<p className="bl-notice">
<LockKeyhole size={17}/>{tr("Das Quellgerät verschlüsselt die Dateien. Dein Schlüssel wird nicht an den Server übertragen.")}</p>
<p className="bl-muted">{tr("Danach erscheinen der gemeldete Stand und sein tatsächlicher Status in dieser Übersicht.")}</p>
</>}
      {dialog === "health" && <>{devices.map(item => <div className="bl-health-device" key={item.id}>
<h3>{item.name}{item.revoked ? tr(" · Gerät getrennt") : ""}</h3>
<dl>
<dt>{tr("Letzte Sicherung")}</dt>
<dd>{date(item.last_backup)}</dd>
<dt>{tr("Vollständig geprüft")}</dt>
<dd>{date(item.last_check)}</dd>
<dt>{tr("Letzter Restore")}</dt>
<dd>{date(item.last_restore)}</dd>
<dt>{tr(operation[item.backup_operation] || "Sicherung")}</dt>
<dd>{tr(states[item.backup_state] || item.backup_state)}</dd>
</dl>{item.backup_error && <p role="status">{tr(errors[item.backup_error] || "Fehler – Details auf dem Desktop prüfen")}</p>}</div>)}<p className="bl-muted">{tr("Eine vollständige Prüfung bestätigt die gelesenen Sicherungsdaten. Ein Restore bleibt eine eigene Aktion; ein pauschal bestandener Wiederherstellungstest wird daraus nicht abgeleitet.")}</p>
</>}
      {dialog === "retention" && <>{busy && <p role="status">{tr("Aufbewahrungsplan wird berechnet …")}</p>}{retention && <>
<p className="bl-muted">{devices.find(item => item.id === plan.device)?.name} · {plan.days} {tr("Tage")} / {plan.weeks} {tr("Wochen")} / {plan.months} {tr("Monate")}</p>
<dl className="bl-summary">
<dt>{tr("Stände insgesamt")}</dt>
<dd>{count(retention.total)}</dd>
<dt>{tr("Würden entfallen")}</dt>
<dd>{count(retention.removed)}</dd>
<dt>{tr("Bleiben erhalten")}</dt>
<dd>{count(retention.kept)}</dd>
<dt>{tr("Als wichtig geschützt")}</dt>
<dd>{count(retention.pinned)}</dd>
<dt>{tr("Frei werdender Speicher")}</dt>
<dd>{tr("Erst nach Datenprüfung bestimmbar")}</dd>
</dl>{retention.candidates.length > 0 && <details>
<summary>{tr("Beispiele für entfallende Stände")}</summary>{retention.candidates.slice(0, 5).map(item => <p key={item.snapshot_id}>{item.label || date(item.captured_at)}</p>)}</details>}<p className="bl-notice">
<LockKeyhole size={17}/>{tr("Nur Vorschau. Es werden keine Sicherungen gelöscht und der Löschschutz bleibt aktiv.")}</p>
</>}</>}
      {message && <p role="status" className="bl-notice">{message}</p>}
      </div>
<div className="bl-dialog-foot">{dialog === "restore" && step < 4 ? <>
<button className="secondary" disabled={busy} onClick={() => step === 1 ? close() : setStep(current => current - 1)}>{step === 1 ? tr("Abbrechen") : <>
<ArrowLeft size={16}/>{tr("Zurück")}</>}</button>
<button className="primary" disabled={busy || !target || step === 3 && !confirmed} onClick={() => step === 3 ? void prepareRestore() : setStep(current => current + 1)}>{tr(step === 3 ? target === source ? "Vorbereitung abschließen" : "Zugriff für eine Stunde freigeben" : "Weiter")}<ArrowRight size={16}/>
</button>
</> : <button className="secondary" disabled={busy} onClick={close}>{tr("Schließen")}</button>}</div>
    </dialog>
  </div>;
}
