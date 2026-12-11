import { ActionPanel, actionOperation } from "./action-panel";
import { useEffect, useState } from "react";
import { api } from "./api";
import { tr, locale } from "./i18n";
const operations: Record<string, string> = {
  services: "Dienste prüfen",
  "restart-watch": "Lumen-Wächter neu starten",
  "restart-jobs": "Lumen-Auftragsdienst neu starten",
  "update-check": "Lumen-Update prüfen",
  "update-apply": "Geprüftes Lumen-Update installieren",
};
type Device = {
  id: string;
  name: string;
  owned: boolean;
  operations: string[];
};
type Receipt = {
  request_id: string;
  devices: string[];
  operation: string;
  revision?: string;
};
export function DeviceManagers({ device }: { device: string }) {
  const [open, setOpen] = useState(false),
    [rows, setRows] = useState<any[]>([]),
    [email, setEmail] = useState(""),
    [rights, setRights] = useState(["services"]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  async function load() {
    setRows(await api("/devices/" + device + "/managers"));
  }
  useEffect(() => {
    if (open) load().catch((e) => setError(e.message));
  }, [open, device]);
  async function save(id?: string) {
    setBusy(true);
    setError("");
    try {
      await api(
        "/devices/" + device + "/managers" + (id ? "/" + id : ""),
        id ? undefined : { email, operations: rights },
        id ? "DELETE" : "PUT",
      );
      await load();
      if (!id) setEmail("");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>{tr("Verwaltung freigeben")}</summary>
      <p className="muted">
        {tr(
          "Nur die ausgewählten Aktionen werden freigegeben. Das Gerät benötigt zusätzlich die Fähigkeit zur Verwaltung.",
        )}
      </p>
      <fieldset disabled={busy}>
        <legend>{tr("Anderes Lumen-Konto")}</legend>
        <label>
          {tr("E-Mail")}
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            maxLength={254}
          />
        </label>
        {Object.entries(operations).map(([key, name]) => (
          <label className="check" key={key}>
            <input
              type="checkbox"
              checked={rights.includes(key)}
              onChange={(e) =>
                setRights(
                  e.target.checked
                    ? [...rights, key]
                    : rights.filter((r) => r !== key),
                )
              }
            />
            {tr(name)}
          </label>
        ))}
        <button
          className="secondary"
          disabled={!email.trim() || !rights.length}
          onClick={() => save()}
        >
          {tr("Freigabe speichern")}
        </button>
        {rows.map((r) => (
          <div className="list-row" key={r.id}>
            <span>
              <strong>{r.name}</strong>
              <small>{r.email}</small>
              <small>
                {r.operations.map((o: string) => tr(operations[o])).join(" · ")}
              </small>
            </span>
            <button className="secondary" onClick={() => save(r.id)}>
              {tr("Widerrufen")}
            </button>
          </div>
        ))}
      </fieldset>
      {error && <p role="alert">{error}</p>}
    </details>
  );
}
export function DeviceManagement({ refreshKey }: { refreshKey: string }) {
  const [inspecting, setInspecting] = useState<string | null>(null);
  const [devices, setDevices] = useState<Device[]>([]),
    [selected, setSelected] = useState<string[]>([]),
    [operation, setOperation] = useState("services"),
    [revision, setRevision] = useState("");
  const [schedules, setSchedules] = useState<any[]>([]),
    [scheduleName, setScheduleName] = useState(""),
    [firstRun, setFirstRun] = useState(""),
    [interval, setIntervalMinutes] = useState(1440),
    [scheduleId, setScheduleId] = useState("");
  const [batch, setBatch] = useState<any>(null),
    [receipt, setReceipt] = useState<Receipt | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    api<any[]>("/device-schedules")
      .then(setSchedules)
      .catch((e) => setError(e.message));
  }, []);
  async function saveSchedule() {
    setBusy(true);
    setError("");
    const id = scheduleId || crypto.randomUUID();
    setScheduleId(id);
    try {
      await api(
        "/device-schedules/" + id,
        {
          name: scheduleName,
          first_run: new Date(firstRun).toISOString(),
          interval_minutes: interval,
          request: {
            request_id: id,
            devices: selected,
            operation,
            ...(operation === "update-apply" ? { revision } : {}),
          },
        },
        "PUT",
      );
      setSchedules(await api("/device-schedules"));
      setScheduleId("");
      setScheduleName("");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const available = devices.filter((d) => d.operations.includes(operation));
  const waiting = batch?.actions.some(
    (a: any) => !a.expired && ["pending", "claimed"].includes(a.state),
  );
  useEffect(() => {
    api<Device[]>("/managed-devices")
      .then(setDevices)
      .catch((e) => setError(e.message));
  }, [refreshKey]);
  useEffect(() => {
    if (!waiting) return;
    let live = true;
    const timer = setInterval(
      () =>
        api("/device-management/" + batch.id)
          .then((r) => {
            if (live) setBatch(r);
          })
          .catch((e) => {
            if (live) {
              setError(e.message);
              if (e.status === 403) setBatch(null);
            }
          }),
      2500,
    );
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [batch?.id, waiting]);
  async function submit(ids: string[]) {
    const body = receipt ?? {
      request_id: crypto.randomUUID(),
      devices: ids,
      operation,
      ...(operation === "update-apply" ? { revision } : {}),
    };
    setReceipt(body);
    setBusy(true);
    setError("");
    try {
      setBatch(await api("/device-management", body));
      setReceipt(null);
    } catch (e: any) {
      setError(e.message);
      if (e.status >= 400 && e.status < 500) setReceipt(null);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel">
      <h2>{tr("Desktops verwalten")}</h2>
      <p className="muted">
        {tr(
          "Freigegebene Aktionen laufen über den Desktop-Verbindungsdienst. Updates verwenden eine zuvor geprüfte Version; Systempakete bleiben unverändert.",
        )}
      </p>
      <fieldset disabled={busy || !!receipt || !!waiting}>
        <legend>{tr("Verwaltungsaktion")}</legend>
        <label>
          {tr("Aktion")}
          <select
            aria-label={tr("Aktion")}
            value={operation}
            onChange={(e) => {
              setOperation(e.target.value);
              setSelected([]);
            }}
          >
            {Object.entries(operations).map(([key, name]) => (
              <option key={key} value={key}>
                {tr(name)}
              </option>
            ))}
          </select>
        </label>
        {operation === "update-apply" && (
          <label>
            {tr("Geprüfte Version")}
            <input
              value={revision}
              pattern="[a-f0-9]{40}"
              maxLength={40}
              onChange={(e) => setRevision(e.target.value)}
            />
          </label>
        )}
        <div className="diagnostic-targets">
          {available.map((d) => (
            <label key={d.id}>
              <input
                type="checkbox"
                checked={selected.includes(d.id)}
                onChange={(e) =>
                  setSelected(
                    e.target.checked
                      ? [...selected, d.id]
                      : selected.filter((id) => id !== d.id),
                  )
                }
              />
              <span>
                <strong>{d.name}</strong>
                <small>
                  {tr(d.owned ? "Eigenes Gerät" : "Verwaltung freigegeben")}
                </small>
              </span>
            </label>
          ))}
        </div>
        {!available.length && (
          <p>{tr("Keine Geräte für diese Aktion freigegeben.")}</p>
        )}
      </fieldset>
      <button
        className="primary"
        disabled={
          busy ||
          (!receipt &&
            (!!waiting ||
              !selected.length ||
              (operation === "update-apply" &&
                !/^[a-f0-9]{40}$/.test(revision))))
        }
        onClick={() => submit(selected)}
      >
        {tr(
          receipt
            ? "Übermittlung erneut prüfen"
            : "Auf ausgewählten Geräten ausführen",
        )}
      </button>
      <details>
        <summary>{tr("Diese Auswahl regelmäßig ausführen")}</summary>
        <fieldset disabled={busy || !!receipt}>
          <legend>{tr("Zeitplan")}</legend>
          <label>
            {tr("Name")}
            <input
              value={scheduleName}
              maxLength={100}
              onChange={(e) => setScheduleName(e.target.value)}
            />
          </label>
          <label>
            {tr("Erster Lauf")}
            <input
              type="datetime-local"
              value={firstRun}
              onChange={(e) => setFirstRun(e.target.value)}
            />
          </label>
          <label>
            {tr("Abstand")}
            <select
              aria-label={tr("Abstand")}
              value={interval}
              onChange={(e) => setIntervalMinutes(Number(e.target.value))}
            >
              <option value={60}>{tr("Stündlich")}</option>
              <option value={1440}>{tr("Täglich")}</option>
              <option value={10080}>{tr("Wöchentlich")}</option>
            </select>
          </label>
          <p className="muted">
            {tr(
              "Die aktuelle Geräteauswahl und Aktion werden fest gespeichert. Eine Änderung der Gruppe erweitert den Zeitplan nicht.",
            )}
          </p>
          <button
            className="secondary"
            disabled={
              !scheduleName.trim() ||
              !firstRun ||
              !selected.length ||
              (operation === "update-apply" && !/^[a-f0-9]{40}$/.test(revision))
            }
            onClick={saveSchedule}
          >
            {tr("Zeitplan speichern")}
          </button>
        </fieldset>
        {schedules.map((s) => (
          <div className="list-row" key={s.id}>
            <span>
              <strong>{s.name}</strong>
              <small>
                {tr(s.enabled ? "Nächster Lauf" : "Pausiert")}:{" "}
                {s.enabled
                  ? new Date(s.next_run).toLocaleString(locale())
                  : tr(s.last_error)}
              </small>
              <small>
                {tr(operations[s.request.operation])} ·{" "}
                {s.request.devices.length} {tr("Geräte")}
              </small>
            </span>
            <button
              className="secondary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  await api("/device-schedules/" + s.id, undefined, "DELETE");
                  setSchedules(await api("/device-schedules"));
                } catch (e: any) {
                  setError(e.message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              {tr("Zeitplan entfernen")}
            </button>
            {s.last_request && (
              <button
                className="secondary"
                onClick={() =>
                  api("/device-management/" + s.last_request)
                    .then(setBatch)
                    .catch((e) => setError(e.message))
                }
              >
                {tr("Letztes Ergebnis")}
              </button>
            )}
          </div>
        ))}
      </details>
      {error && <p role="alert">{error}</p>}
      {batch?.actions.map((a: any) => (
        <div className="list-row" key={a.id}>
          <span>
            <strong>
              {devices.find((d) => d.id === a.device_id)?.name ?? a.device_id}
            </strong>
            <small>
              {tr(
                a.expired
                  ? "Abgelaufen"
                  : ((
                      {
                        pending: "Wartet auf Desktop",
                        claimed: "Läuft",
                        completed: "Abgeschlossen",
                        failed: "Fehlgeschlagen",
                      } as Record<string, string>
                    )[a.state] ?? a.state),
              )}
            </small>
            {a.result?.services &&
              Object.entries(a.result.services).map(([name, state]) => (
                <small key={name}>
                  {name}: {String(state)}
                </small>
              ))}
            {a.result?.version && (
              <small>
                {tr("Geprüfte Version")}: {a.result.version}
              </small>
            )}
          </span>
          <button className="secondary" onClick={() => setInspecting(a.id)}>{tr("Fortschritt ansehen")}</button>
          {a.result?.operation === "update-check" && !waiting && (
            <button
              className="secondary"
              onClick={() => {
                setRevision(a.result.version);
                setOperation("update-apply");
                setSelected([a.device_id]);
              }}
            >
              {tr("Diese Version verwenden")}
            </button>
          )}
        </div>
      ))}
      {batch?.actions.filter((a: any) => a.id === inspecting).map((a: any) => <ActionPanel key={a.id} action={a} operation={actionOperation(a)} name={devices.find(d => d.id === a.device_id)?.name ?? "Desktop"} busy={busy} error={error} onClose={() => setInspecting(null)} />)}
    </section>
  );
}
