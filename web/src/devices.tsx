import { desktopRequirements } from "./desktop-requirements";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowRight,
  Check,
  Clock,
  Cpu,
  Download,
  HardDrive,
  Monitor,
  Smartphone,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { isMobilePresentation } from "./app-routes";
import { PageTitle, Empty } from "./ui";
import { DeviceRights } from "./device-rights";
import { DeviceManagement, DeviceManagers } from "./device-management";
import { DeviceDiagnostics } from "./device-diagnostics";
import { DeviceWake } from "./device-wake";
import { MobileLogin } from "./mobile-login";
import { MobileDeviceDetails, mobileSessionStatus } from "./mobile-device-details";
import { DevicePairing } from "./device-pairing";
import { DeviceLifecycle } from "./device-lifecycle";
import { DeviceConnectionActions } from "./device-connection-actions";
import { DeviceData } from "./device-data";
import { gib } from "./native-apps";
import { ActionPanel, actionLabels, actionOperation, actionTitle } from "./action-panel";
import "./devices.css";

type Device = {
  id: string;
  kind?: "mobile" | "desktop";
  expires?: string;
  session_active?: boolean;
  name: string;
  capabilities: string[];
  revoked: boolean;
  last_seen: string | null;
  created: string;
  inventory_seen?: string;
  inventory?: {
    os: string;
    architecture: string;
    connector: string;
    lumen: string;
    supported: string[];
    status_access?: boolean;
  };
  snapshot?: {
    measured: string;
    cpu: number | null;
    memory_used: number | null;
    memory_total: number | null;
    disk_used: number | null;
    disk_total: number | null;
    cores: number;
    receive: number | null;
    send: number | null;
  };
  wake_profile?: { relay: string; mac: string; broadcast: string };
  memory_synced_at?: string;
  memory_synced_count?: number;
  /** The desktop holds the person's own key of its conversation (`devices.seat_hash`): the device counts as her there. */
  conversation_key?: boolean;
  /** With that key: until when it counts as her, from her last confirmation, and whether that is over (the Server's clock). */
  confirmed_until?: string | null;
  confirmation_expired?: boolean;
};
type Command = {
  device: string;
  label: string;
  path: string;
  body: Record<string, unknown>;
};
const online = (d: Device) =>
  !d.revoked && d.session_active !== false && !!d.last_seen && Date.now() - Date.parse(d.last_seen) < 90000;
const automatic = (d: Device) =>
  !d.revoked &&
  d.capabilities.includes("desktop") &&
  d.capabilities.includes("system_read") &&
  d.inventory?.status_access === true;
const stamp = (value?: string | null) =>
  value
    ? new Date(value).toLocaleString(locale(), {
        dateStyle: "medium",
        timeStyle: "short",
      })
    : tr("Noch nicht gemeldet");
const labels = actionLabels;
const actionName = actionTitle;
const actionState = (a: any) =>
  tr(
    a.expired
      ? "Abgelaufen"
      : ((
          {
            pending: "Wartet auf Desktop",
            claimed: "In Arbeit",
            completed:
              a.app === "wake" ? "Wecksignal gesendet" : "Abgeschlossen",
            failed: "Fehlgeschlagen",
            declined: "Abgelehnt",
          } as Record<string, string>
        )[a.state] ?? a.state),
  );

export function Devices({
  action,
}: {
  action: (fn: () => Promise<unknown>) => Promise<void>;
}) {
  const [rows, setRows] = useState<Device[]>([]),
    [managed, setManaged] = useState<any[]>([]);
  const [selected, setSelected] = useState(
    new URLSearchParams(location.search).get("device") ?? "",
  );
  const [tab, setTab] = useState("Übersicht"),
    [query, setQuery] = useState("");
  const [actionPanel, setActionPanel] = useState<{ device: string; request?: string; identity?: string; operation: string } | null>(null);
  const actionTrigger = useRef<HTMLElement | null>(null);
  const [historyDevice, setHistoryDevice] = useState("");
  const [dismissing, setDismissing] = useState<string | null>(null);
  const [history, setHistory] = useState<any[]>([]),
    [error, setError] = useState(""),
    [loaded, setLoaded] = useState(false);
  const [modal, setModal] = useState<"add" | "pair" | "mobile" | "fleet" | null>(null);
  const [reconnecting, setReconnecting] = useState<Device | null>(null);
  function reconnect(d: Device) { setReconnecting(d); setModal(d.kind === 'mobile' ? 'mobile' : 'pair'); }
  const [command, setCommand] = useState<Command | null>(null),
    [sending, setSending] = useState(false);
  const commandLock = useRef(false),
    autoRequested = useRef(new Set<string>());
  const dialog = useRef<HTMLDialogElement>(null);
  const device =
    rows.find((d) => d.id === selected) ??
    rows.find((d) => !d.revoked) ??
    rows[0];
  const id = device?.id;
  const load = useCallback(async () => {
    const [d, m] = await Promise.all([
      api<Device[]>("/devices"),
      api<any[]>("/managed-devices"),
    ]);
    setRows(d);
    setManaged(m);
    setLoaded(true);
  }, []);
  useEffect(() => {
    let live = true;
    const poll = () =>
      load().catch((e) => {
        if (live) setError(e.message);
      });
    poll();
    const timer = setInterval(poll, 10000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [load]);
  useEffect(() => {
    if (!id || device?.kind === "mobile") {
      setHistory([]);
      return;
    }
    let live = true;
    const poll = () =>
      api<any[]>("/desktop-actions?device_id=" + encodeURIComponent(id))
        .then((r) => {
          if (live) {
            setHistory(r);
            setHistoryDevice(id);
          }
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    poll();
    const timer = setInterval(poll, actionPanel?.device === id ? 1000 : 5000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [id, device?.kind, actionPanel?.device]);
  useEffect(() => {
    if (!modal) return;
    dialog.current?.showModal();
  }, [modal]);
  function choose(next: string) {
    setActionPanel(null);
    setSelected(next);
    setTab("Übersicht");
    const url = new URL(location.href);
    url.searchParams.set("device", next);
    window.history.replaceState({}, "", url);
  }
  async function submit(next: Command) {
    if (commandLock.current) return;
    commandLock.current = true;
    setSending(true);
    setCommand(next);
    setError("");
    try {
      const receipt = await api(next.path, next.body);
      if (next.device === id && Array.isArray(receipt.actions))
        setHistory((items) => [...receipt.actions, ...items.filter((a) => !receipt.actions.some((r: any) => r.id === a.id))]);
      setCommand(null);
      await load();
      if (next.device === id)
        setHistory(
          await api(
            "/desktop-actions?device_id=" + encodeURIComponent(next.device),
          ),
        );
    } catch (e: any) {
      setError(e.message);
      if (e.status >= 400 && e.status < 500) setCommand(null);
    } finally {
      commandLock.current = false;
      setSending(false);
    }
  }
  function snapshot(d: Device, show = true) {
    const requestId = crypto.randomUUID();
    if (show) openAction("system_snapshot", requestId);
    return submit({
      device: d.id,
      label: tr("Systemstatus"),
      path: "/device-diagnostics",
      body: { request_id: requestId, devices: [d.id] },
    });
  }
  async function dismissAttempt(identity: string) {
    setDismissing(identity);
    setError("");
    try {
      await api("/desktop-actions/" + identity + "/dismiss", {});
      setHistory((items) => items.filter((a) => a.id !== identity));
    } catch (e: any) {
      setError(e.message);
    } finally {
      setDismissing(null);
    }
  }
  useEffect(() => {
    if (
      !device ||
      historyDevice !== device.id ||
      !automatic(device) ||
      !online(device) ||
      command ||
      autoRequested.current.has(device.id)
    )
      return;
    autoRequested.current.add(device.id);
    if (
      history.some(
        (a) =>
          a.device_id === device.id &&
          a.app === "system_snapshot" &&
          !a.expired &&
          ["pending", "claimed"].includes(a.state),
      )
    )
      return;
    // One request per selected device per visit, not a repeating task producer.
    if (
      !device.snapshot ||
      Date.now() - Date.parse(device.snapshot.measured) > 60000
    )
      void snapshot(device, false);
  }, [
    id,
    historyDevice,
    device?.inventory?.status_access,
    device?.capabilities.join(","),
    device?.last_seen,
    command,
  ]);
  const related = history.filter(
    (a) => a.device_id === id || a.wake_target === id,
  );
  const pending = related.some(
    (a) => !a.expired && ["pending", "claimed"].includes(a.state),
  );
  const operations = managed.find((d) => d.id === id)?.operations ?? [];
  const checked = related.find(
    (a) => a.state === "completed" && a.result?.operation === "update-check",
  )?.result?.version;
  const panelAction = related.find(a => actionPanel?.identity ? a.id === actionPanel.identity
    : actionOperation(a) === actionPanel?.operation && (a.management?.request_id === actionPanel?.request || a.batch_id === actionPanel?.request || a.id === actionPanel?.request));
  function openAction(operation: string, request?: string, identity?: string) {
    if (!id) return;
    setError("");
    actionTrigger.current = document.activeElement as HTMLElement;
    setActionPanel({ device: id, request, identity, operation });
  }
  function recordWake(value: any) {
    setHistory(items => [value, ...items.filter(a => a.id !== value.id)]);
  }
  async function manage(operation: string) {
    if (!device) return;
    if (
      !["services", "update-check"].includes(operation) &&
      !confirm(tr(labels[operation]) + " · " + device.name + "?")
    )
      return;
    const requestId = crypto.randomUUID();
    openAction(operation, requestId);
    await submit({
      device: device.id,
      label: tr(labels[operation]),
      path: "/device-management",
      body: {
        request_id: requestId,
        devices: [device.id],
        operation,
        ...(operation === "update-apply" ? { revision: checked } : {}),
      },
    });
  }
  const status = (d: Device) =>
    tr(
      d.kind === "mobile" ? (d.revoked ? "Getrennt" : mobileSessionStatus(d.session_active)) : d.revoked
        ? "Getrennt / verwaist"
        : online(d)
          ? "Verbunden"
          : !d.last_seen
            ? "Wartet auf erste Verbindung"
            : "Nicht erreichbar",
    );
  const statusBadge = (d: Device) => (
    <span className={"dw-status " + (online(d) ? "is-online" : "")}>
      <i />
      {status(d)}
    </span>
  );
  const cards = (all = false) => (
    <div className="dw-actions">
      {Object.entries(labels)
        .filter(
          ([key]) =>
            ["services", "update-check", "update-apply", "restart-watch", "restart-jobs"].includes(key) &&
            (all || ["services", "update-check", "restart-watch"].includes(key)),
        )
        .map(([key, label]) => {
          const supported = device?.inventory?.supported?.includes(
            key.startsWith("update") ? "update" : "services",
          );
          const reason =
            !device || !online(device)
              ? tr("Gerät nicht erreichbar")
              : !supported
                ? tr("Client aktualisieren")
                : !device.capabilities.includes("manage") && !automatic(device)
                  ? tr("Systemabfragen sind ausgeschaltet")
                  : !operations.includes(key)
                    ? tr("Verwaltung nicht freigegeben")
                    : key === "update-apply" && !checked
                      ? tr("Zuerst Updates prüfen")
                      : null;
          const Icon = key.startsWith("update")
            ? Download
            : key === "services"
              ? Activity
              : RefreshCw;
          return (
            <button
              key={key}
              className="dw-action"
              disabled={!!reason || sending || !!command || pending}
              title={reason ?? undefined}
              onClick={() => manage(key)}
            >
              <Icon size={20} />
              <span>
                <strong>{tr(label)}</strong>
                <small>
                  {reason ??
                    tr(
                      ["services", "update-check"].includes(key)
                        ? "Ohne Rückfrage"
                        : "Am Server erlauben",
                    )}
                </small>
              </span>
            </button>
          );
        })}
    </div>
  );
  return (
    <div className="device-page">
      <PageTitle eyebrow={tr("DEINE VERBINDUNGEN")} title={tr("Deine Geräte.")}>
        <div className="inline-actions">
          <button className="secondary" onClick={() => setModal("fleet")}>
            {tr("Mehrere Geräte")}
          </button>
          {!isMobilePresentation() && <button className="primary" onClick={() => { setReconnecting(null); setModal("add"); }}>
            <Plus size={18} />
            {tr("Gerät hinzufügen")}
          </button>}
        </div>
      </PageTitle>
      <p className="dw-subtitle">
        {tr("Verbunden bleiben. Von hier aus handeln.")}
      </p>
      {isMobilePresentation() && <p className="dw-access-hint">{tr("Für neue Geräte oder zusätzliche Freigaben wähle im App-Menü „Im Browser anmelden“. Vorhandene Verbindungen kannst du hier prüfen, trennen und wiederherstellen.")}</p>}
      {error && (
        <p className="dw-notice" role="alert">
          {error}
        </p>
      )}
      {command && (
        <div className="dw-notice" role="status">
          {command.label} · {rows.find((d) => d.id === command.device)?.name}
          <span>
            {tr(
              sending
                ? "Wird übermittelt …"
                : "Antwort ausgeblieben. Den gleichen Auftrag erneut prüfen.",
            )}
          </span>
          {!sending && (
            <button className="secondary" onClick={() => submit(command)}>
              {tr("Übermittlung erneut prüfen")}
            </button>
          )}
        </div>
      )}
      {!loaded ? (
        <p role="status">{tr("Geräte werden geladen …")}</p>
      ) : !device ? (
        <Empty
          icon={Monitor}
          title={tr("Noch kein Gerät verbunden")}
          text={desktopRequirements()}
        />
      ) : (
        <div className={"dw-split" + (actionPanel?.device === id ? " has-service-panel" : "")}>
          <aside className="dw-list" aria-label={tr("Meine Geräte")}>
            <div className="dw-list-label">
              <span>{tr("MEINE GERÄTE")}</span>
              <span>
                {rows.filter(d => d.kind !== "mobile" && !d.revoked).length} {tr("Desktop")} · {rows.filter(d => d.kind === "mobile").length} {tr("Mobil")}
              </span>
            </div>
            <label className="dw-search">
              <Search size={17} />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={tr("Gerät suchen …")}
                aria-label={tr("Geräte suchen")}
              />
            </label>
            <div className="dw-device-items">
              {rows
                .filter((d) =>
                  d.name
                    .toLocaleLowerCase()
                    .includes(query.toLocaleLowerCase()),
                )
                .map((d) => (
                  <button
                    key={d.id}
                    className={"dw-device " + (d.id === id ? "selected" : "")}
                    aria-pressed={d.id === id}
                    onClick={() => choose(d.id)}
                  >
                    {d.kind === "mobile" ? <Smartphone size={27} /> : <Monitor size={27} />}
                    <span>
                      <strong>{d.name}</strong>
                      <small>{status(d)}{d.kind === "mobile" && " · " + stamp(d.created)}{d.confirmation_expired && !d.revoked && " · " + tr("Bestätigung abgelaufen")}</small>
                    </span>
                    <i className={online(d) ? "live" : ""} />
                  </button>
                ))}
              {rows.every(
                (d) =>
                  !d.name
                    .toLocaleLowerCase()
                    .includes(query.toLocaleLowerCase()),
              ) && <p className="muted">{tr("Keine Geräte gefunden.")}</p>}
            </div>
            <div className="dw-list-foot">
              <ShieldCheck size={20} />
              <strong>{tr("Deine Geräte. Dein Zugriff.")}</strong>
              <p>
                {tr(
                  "Zugriff prüfen. Verbindungen jederzeit trennen.",
                )}
              </p>
            </div>
          </aside>
          <section className="dw-detail" aria-label={tr("Gerätedetails")}>
            <DeviceConnectionActions key={device.id} device={device} onReconnect={() => reconnect(device)} onChanged={load}/>
            {device.kind === "mobile" ? <><MobileDeviceDetails key={device.id} device={device} onChanged={load} /><DeviceData key={"data-" + device.id} device={device} devices={rows} onChanged={load} onChoose={setSelected} /></> : <>
            <div className="dw-device-hero">
              <div className="dw-device-icon">
                <Monitor size={46} strokeWidth={1.3} />
              </div>
              <div>
                <h2>{device.name}</h2>
                {statusBadge(device)}
                <p>
                  {device.inventory?.os ?? tr("System noch nicht gemeldet")}{" "}
                  {device.inventory?.architecture &&
                    " · " + device.inventory.architecture}
                </p>
              </div>
            </div>
            {device.conversation_key && !device.revoked && (
              <section className={"dw-offline dw-confirmation" + (device.confirmation_expired ? " is-expired" : "")} aria-label={tr("Gespräch am Desktop")}>
                <div>
                  <h3>{tr(device.confirmation_expired ? "Bestätigung abgelaufen" : "Gespräch am Desktop")}</h3>
                  <p>{tr(device.confirmation_expired
                    ? "Abgelaufen seit {0}. Lumen antwortet dort weiter. Änderungen behandelt es, als sähe niemand zu: Es schlägt sie vor, außer wo du „ohne Rückfrage“ erlaubt hast."
                    : "Was du dort im Gespräch tippst, behandelt Lumen wie im Browser. Bestätigt bis {0}.").replace("{0}", stamp(device.confirmed_until))}</p>
                </div>
                {isMobilePresentation()
                  ? <p>{tr("Bestätigen kannst du im Browser unter Geräte.")}</p>
                  : <button className={device.confirmation_expired ? "primary" : "secondary"}
                      onClick={() => action(async () => {
                        await api("/devices/" + device.id + "/confirm", {});
                        await load();
                      })}>{tr("Für 30 Tage bestätigen")}</button>}
              </section>
            )}
            {device.revoked && <>
              <DeviceLifecycle key={"orphan:" + device.id} device={device.id} revoked onChanged={load} />
              <button className="secondary" onClick={() => setTab("Serverdaten")}>{tr("Daten für anderes Gerät freigeben")}</button>
            </>}
            <div className="dw-tabs" aria-label={tr("Geräteansicht")}>
              {["Übersicht", "Aktionen", "Verlauf", "Serverdaten", "Verbindung"].map((t) => (
                <button
                  key={t}
                  aria-pressed={tab === t}
                  className={tab === t ? "active" : ""}
                  onClick={() => setTab(t)}
                >
                  {tr(t)}
                </button>
              ))}
            </div>
            {!actionPanel && ["Übersicht", "Aktionen"].includes(tab) && related.slice(0, tab === "Übersicht" ? 1 : 3).map(a => (
              <button className="dw-result" key={a.id} onClick={() => openAction(actionOperation(a), undefined, a.id)}>
                {actionName(a)} · {actionState(a)} · {tr("Fortschritt ansehen")}
              </button>
            ))}
            {tab === "Übersicht" && (
              <>
                {!online(device) && (
                  <div className="dw-offline">
                    <h3>{status(device)}</h3>
                    <p>
                      {tr("Letzter Kontakt")}: {stamp(device.last_seen)}
                    </p>
                    {!device.revoked && (
                      <DeviceWake
                        key={device.id}
                        device={device}
                        devices={rows.filter(d => d.kind !== "mobile")}
                        reload={load}
                        onStart={request => openAction("wake", request)} onAction={recordWake} onError={setError} onBusy={setSending}
                        recent={related.find(
                          (a) =>
                            a.app === "wake" && a.wake_target === device.id,
                        )}
                      />
                    )}
                  </div>
                )}
                <div className="dw-section-label">
                  <h3>{tr("System im Blick")}</h3>
                  <span>
                    {device.snapshot
                      ? tr("Gemessen") + " · " + stamp(device.snapshot.measured)
                      : tr("Noch keine Messwerte")}
                  </span>
                </div>
                <div className="dw-metrics">
                  {[
                    {
                      icon: Cpu,
                      label: "Prozessor",
                      value:
                        device.snapshot?.cpu == null
                          ? "—"
                          : device.snapshot.cpu + " %",
                      percent: device.snapshot?.cpu,
                      detail: device.snapshot
                        ? device.snapshot.cores + " " + tr("Kerne")
                        : "",
                    },
                    {
                      icon: Activity,
                      label: "Arbeitsspeicher",
                      value: gib(device.snapshot?.memory_used ?? null),
                      percent:
                        device.snapshot?.memory_total &&
                        device.snapshot.memory_used != null
                          ? (device.snapshot.memory_used /
                              device.snapshot.memory_total) *
                            100
                          : null,
                      detail:
                        tr("Gesamt") +
                        " " +
                        gib(device.snapshot?.memory_total ?? null),
                    },
                    {
                      icon: HardDrive,
                      label: "Speicher",
                      value: gib(device.snapshot?.disk_used ?? null),
                      percent:
                        device.snapshot?.disk_total &&
                        device.snapshot.disk_used != null
                          ? (device.snapshot.disk_used /
                              device.snapshot.disk_total) *
                            100
                          : null,
                      detail:
                        tr("Gesamt") +
                        " " +
                        gib(device.snapshot?.disk_total ?? null),
                    },
                  ].map(({ icon: Icon, label, value, percent, detail }) => (
                    <div className="dw-metric" key={label}>
                      <span>
                        <Icon size={16} />
                        {tr(label)}
                      </span>
                      <strong>{value}</strong>
                      <div className="dw-meter">
                        <i
                          style={{
                            width:
                              Math.max(0, Math.min(100, percent ?? 0)) + "%",
                          }}
                        />
                      </div>
                      <small>{detail || tr("Nicht verfügbar")}</small>
                    </div>
                  ))}
                </div>
                <div className="dw-refresh">
                  <span>
                    {tr(
                      !online(device)
                        ? "Letzter bekannter Stand"
                        : automatic(device)
                          ? "Automatische Abfragen freigegeben"
                          : "Systemabfragen sind ausgeschaltet",
                    )}
                  </span>
                  <button
                    className="dw-text"
                    disabled={
                      !automatic(device) ||
                      !online(device) ||
                      sending ||
                      !!command ||
                      pending
                    }
                    onClick={() => snapshot(device)}
                  >
                    <RefreshCw size={14} />
                    {tr(pending ? "Abfrage läuft …" : "Aktualisieren")}
                  </button>
                </div>
                {!automatic(device) && !device.revoked && (
                  <p className="dw-access-hint">
                    {tr(
                      "Systemabfragen sind standardmäßig aktiv. Prüfe den Schalter unter Verbindung und in Lumen → Einstellungen → Serververbindung. Bei älteren Clients ist ein Update nötig.",
                    )}
                  </p>
                )}
                <div className="dw-section-label">
                  <h3>{tr("Was du hier tun kannst")}</h3>
                  <button
                    className="dw-text"
                    onClick={() => setTab("Aktionen")}
                  >
                    {tr("Alle Aktionen")}
                    <ArrowRight size={16} />
                  </button>
                </div>
                {cards()}
                <div className="dw-trust">
                  <ShieldCheck size={17} />
                  <span>
                    {tr(
                      automatic(device)
                        ? "Vertraut verbunden · Systemabfragen laufen, ohne dass du sie am Gerät erlaubst."
                        : "Die freigegebenen Fähigkeiten bestimmst du unter Verbindung.",
                    )}
                  </span>
                </div>
                <div className="dw-bottom">
                  <section>
                    <h3>{tr("Verbindung")}</h3>
                    {[
                      ["Letzter Kontakt", stamp(device.last_seen)],
                      [
                        "Connector",
                        device.inventory?.connector ?? tr("Nicht gemeldet"),
                      ],
                      [
                        "Lumen-Version",
                        device.inventory?.lumen &&
                        device.inventory.lumen !== "unknown"
                          ? device.inventory.lumen.slice(0, 12)
                          : tr("Nicht gemeldet"),
                      ],
                      ...(device.kind === "desktop" && !device.conversation_key
                        ? [
                            [
                              "Gespräch am Desktop",
                              tr(
                                "Nicht verbunden · Änderungen nur als Vorschlag, bis die Verbindung wiederhergestellt ist",
                              ),
                            ],
                          ]
                        : []),
                    ].map(([k, v]) => (
                      <div className="dw-info-line" key={k}>
                        <span>{tr(k)}</span>
                        <strong>{v}</strong>
                      </div>
                    ))}
                  </section>
                  <section>
                    <h3>{tr("Letzte Aktivitäten")}</h3>
                    {related.length ? (
                      related.slice(0, 3).map((a) => (
                        <div className="dw-info-line" key={a.id}>
                          <span>
                            {a.state === "completed" ? (
                              <Check size={15} />
                            ) : (
                              <Clock size={15} />
                            )}{" "}
                            {actionName(a)}
                          </span>
                          <button className="dw-text" onClick={() => openAction(actionOperation(a), undefined, a.id)}>{actionState(a)}</button>
                        </div>
                      ))
                    ) : (
                      <p className="muted">{tr("Noch keine Geräteaktionen")}</p>
                    )}
                  </section>
                </div>
              </>
            )}
            {tab === "Aktionen" && (
              <>
                <p className="dw-access-hint">
                  {tr(
                    "Prüfungen starten direkt. Jede Änderung erlaubst du hier am Server.",
                  )}
                </p>
                {cards(true)}
                {!device.revoked && (
                  <div className="dw-wake-section">
                    <h3>Wake-on-LAN</h3>
                    <DeviceWake
                      key={device.id}
                      device={device}
                      devices={rows.filter(d => d.kind !== "mobile")}
                      reload={load}
                        onStart={request => openAction("wake", request)} onAction={recordWake} onError={setError} onBusy={setSending}
                      recent={related.find(
                        (a) => a.app === "wake" && a.wake_target === device.id,
                      )}
                    />
                  </div>
                )}

              </>
            )}
            {tab === "Verlauf" && (
              <div className="dw-history">
                {related.length ? (
                  related.map((a) => (
                    <article key={a.id}>
                      <div className="dw-history-icon">
                        {a.state === "completed" ? <Check /> : <Clock />}
                      </div>
                      <div>
                        <strong>{actionName(a)}</strong>
                        <small>{stamp(a.created)}</small>
                      </div>
                      <span>{actionState(a)}</span>
                      <button className="dw-text" onClick={() => openAction(actionOperation(a), undefined, a.id)}>{tr(a.management?.operation === "services" ? "Prüfung ansehen" : "Fortschritt ansehen")}</button>
                      {(["failed", "declined"].includes(a.state) || a.expired) && (
                        <button
                          className="dw-dismiss"
                          title={tr("Versuch löschen")}
                          aria-label={tr("Versuch löschen") + ": " + actionName(a)}
                          disabled={dismissing !== null}
                          onClick={() => void dismissAttempt(a.id)}
                        >
                          <Trash2 size={17} />
                        </button>
                      )}
                    </article>
                  ))
                ) : (
                  <Empty
                    icon={Clock}
                    title={tr("Noch keine Geräteaktionen")}
                    text={tr(
                      "Systemabfragen, Änderungen und Weckversuche erscheinen hier.",
                    )}
                  />
                )}
              </div>
            )}
            {tab === "Serverdaten" && <DeviceData key={device.id} device={device} devices={rows} onChanged={load}
              onChoose={next => { choose(next); setTab("Serverdaten"); }} />}
            {tab === "Verbindung" && (
              <div className="dw-connection">
                <h3>{tr("Einmal freigegeben. Jederzeit widerrufbar.")}</h3>
                <p className="muted">
                  {tr(
                    "Diese Verbindung gehört zu deinem Konto. Systemabfragen sind standardmäßig aktiv und lassen sich jederzeit ausschalten.",
                  )}
                </p>
                <div className="dw-info-line">
                  <span>{tr("Verbunden seit")}</span>
                  <strong>{stamp(device.created)}</strong>
                </div>
                <div className="dw-info-line">
                  <span>{tr("Inventar gemeldet")}</span>
                  <strong>{stamp(device.inventory_seen)}</strong>
                </div>
                {device.memory_synced_at && (
                  <div className="dw-info-line">
                    <span>{tr("Gedächtnis bestätigt")}</span>
                    <strong>
                      {device.memory_synced_count} ·{" "}
                      {stamp(device.memory_synced_at)}
                    </strong>
                  </div>
                )}
                {!device.revoked && (
                  <>
                    <DeviceRights
                      selected={device.capabilities}
                      disabled={sending}
                      onChange={(capabilities) =>
                        action(async () => {
                          await api(
                            "/devices/" + device.id + "/permissions",
                            { capabilities, protocol: 1 },
                            "PUT",
                          );
                          await load();
                        })
                      }
                    />
                    <DeviceManagers key={device.id} device={device.id} />
                    <p className="dw-access-hint">
                      {tr(
                        "Systemabfragen lassen sich hier ausschalten. Ein ausgeschalteter Schalter am Desktop bleibt ebenfalls wirksam.",
                      )}
                    </p>
                    <DeviceLifecycle key={"disconnect:" + device.id} device={device.id} revoked={false} onChanged={load} />
                  </>
                )}
              </div>
            )}
            </>}
          </section>
          {actionPanel?.device === id && <ActionPanel name={device.name} action={panelAction} operation={actionPanel.operation} lastSeen={device.last_seen}
            busy={sending} error={error} onClose={() => { setActionPanel(null); actionTrigger.current?.focus(); }}
            onRetry={!online(device) || pending || command ? undefined : actionPanel.operation === "system_snapshot" && automatic(device) ? () => void snapshot(device)
              : ["services", "update-check"].includes(actionPanel.operation) && operations.includes(actionPanel.operation) ? () => void manage(actionPanel.operation) : undefined} />}

        </div>
      )}
      {modal === "pair" && (
        <DevicePairing
          device={reconnecting ?? undefined}
          onClose={() => setModal(null)}
          onConnected={async (next) => {
            if (next) choose(next);
            await load();
          }}
        />
      )}
      {(modal === "add" || modal === "mobile") && <dialog ref={dialog} className="dw-dialog" aria-label={tr("Gerät hinzufügen")} onCancel={() => setModal(null)}>
        <div className="dw-dialog-heading"><h2>{tr(reconnecting ? "Verbindung wiederherstellen" : modal === "mobile" ? "Lumen Mobile verbinden" : "Gerät hinzufügen")}</h2><button aria-label={tr("Schließen")} onClick={() => { setModal(null); void load().catch(e => setError(e.message)); }}><X size={22}/></button></div>
        {modal === "mobile" ? <MobileLogin headless device={reconnecting ?? undefined} onConnected={load} /> : <>
        {!!rows.length && <div className="dw-existing-devices"><h3>{tr("Schon einmal verbunden?")}</h3><p className="muted">{tr("Wähle den bisherigen Eintrag, damit kein Duplikat entsteht. Die neue Verbindung ersetzt den alten Zugang.")}</p>
          <label>{tr("Bestehendes Gerät wiederverbinden")}<select value="" onChange={e => { const d = rows.find(d => d.id === e.target.value); if (d) reconnect(d); }}>
            <option value="" disabled>{tr("Gerät auswählen …")}</option>
            {rows.map(d => <option key={d.id} value={d.id}>{d.name} · {d.kind === 'mobile' ? 'Mobile' : 'Desktop'} · {stamp(d.created)} · {d.id.slice(0, 8)}</option>)}
          </select></label></div>}
        <p className="muted">{desktopRequirements()}</p>
        <div className="dw-add-options">
          <button className="dw-action" onClick={() => setModal("pair")}><Monitor size={24}/><span><strong>Lumen Desktop</strong><small>{tr("Computer verbinden")}</small></span></button>
          <button className="dw-action" onClick={() => setModal("mobile")}><Smartphone size={24}/><span><strong>Lumen Mobile</strong><small>{tr("Mit QR-Code anmelden")}</small></span></button>
        </div></>}
      </dialog>}
      {modal === "fleet" && (
        <dialog
          ref={dialog}
          className="dw-dialog dw-fleet"
          onCancel={(e) => {
            e.preventDefault();
            setModal(null);
          }}
        >
          <div className="dw-dialog-heading">
            <h2>{tr("Mehrere Geräte verwalten")}</h2>
            <button aria-label={tr("Schließen")} onClick={() => setModal(null)}>
              <X size={22} />
            </button>
          </div>
          <DeviceManagement
            refreshKey={JSON.stringify(rows.map((d) => [d.id, d.capabilities]))}
          />
          <DeviceDiagnostics devices={rows.filter(d => d.kind !== "mobile")} />
        </dialog>
      )}
    </div>
  );
}
