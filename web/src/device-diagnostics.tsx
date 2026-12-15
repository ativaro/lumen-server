import { ActionPanel, actionOperation } from "./action-panel";
import { useEffect, useState } from "react";
import { DeviceGroups } from "./device-groups";
import { Activity } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { gib } from "./native-apps";

type Device = {
  id: string;
  name: string;
  revoked: boolean;
  capabilities: string[];
  last_seen: string | null;
  inventory?: { status_access?: boolean };
};
type Request = { request_id: string; devices: string[] };
type Batch = { id: string; actions: any[] };

export function DeviceDiagnostics({
  devices,
  recent,
}: {
  devices: Device[];
  recent?: string;
}) {
  const [inspecting, setInspecting] = useState<string | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [batch, setBatch] = useState<Batch | null>(null);
  const [receipt, setReceipt] = useState<Request | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const available = devices.filter(
    (d) =>
      !d.revoked &&
      d.capabilities.includes("desktop") &&
      d.capabilities.includes("system_read") &&
      d.inventory?.status_access === true,
  );
  const allowed = (id: string) => available.some((d) => d.id === id);
  const waiting = batch?.actions.some(
    (a) =>
      !a.expired &&
      ["pending", "claimed"].includes(a.state) &&
      allowed(a.device_id),
  );
  useEffect(() => {
    if (batch || receipt) return;
    let active = true;
    (recent
      ? Promise.resolve(recent)
      : api<any[]>("/desktop-actions").then(
          (rows) => rows.find((row) => row.batch_id)?.batch_id,
        )
    )
      .then((id) => (id ? api<Batch>("/device-diagnostics/" + id) : null))
      .then((value) => {
        if (active && value) setBatch(value);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [recent, batch?.id, receipt]);
  useEffect(() => {
    if (!batch || !waiting) return;
    let active = true;
    const timer = window.setInterval(() => {
      api<Batch>("/device-diagnostics/" + batch.id)
        .then((value) => {
          if (active) setBatch(value);
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    }, 2500);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [batch?.id, waiting]);
  async function submit(ids: string[]) {
    const request = receipt ?? {
      request_id: crypto.randomUUID(),
      devices: ids,
    };
    setReceipt(request);
    setBusy(true);
    setError("");
    try {
      setBatch(await api<Batch>("/device-diagnostics", request));
      setReceipt(null);
    } catch (e: any) {
      setError(e.message);
      // Explicit rejection is atomic; a lost response retains this exact receipt.
      if (e.status >= 400 && e.status < 500) setReceipt(null);
    } finally {
      setBusy(false);
    }
  }
  const retry =
    batch?.actions
      .filter(
        (a) => allowed(a.device_id) && (a.expired || a.state === "failed"),
      )
      .map((a) => a.device_id) ?? [];
  const state = (a: any) =>
    a.state === "completed"
      ? tr("Abgeschlossen")
      : !allowed(a.device_id)
        ? tr("Zugriff beendet")
        : a.expired
          ? tr("Abgelaufen")
          : tr(
              (
                {
                  pending: "Wartet auf Desktop",
                  claimed: "Status wird geprüft",
                  declined: "Abgelehnt",
                  failed: "Fehlgeschlagen",
                } as Record<string, string>
              )[a.state] ?? a.state,
            );
  return (
    <section className="panel device-diagnostics">
      <div className="inline-actions">
        <Activity aria-hidden="true" />
        <h2>{tr("Desktops gemeinsam prüfen")}</h2>
      </div>
      <p className="muted">
        {tr(
          "Wähle deine Geräte. Einmal freigegebene Systemabfragen laufen, ohne dass du sie am Desktop jedes Mal erlaubst. Nicht erreichbare Geräte haben fünf Minuten Zeit zu antworten.",
        )}
      </p>
      <DeviceGroups
        selected={selected.filter(allowed)}
        onSelect={(ids) => setSelected(ids.filter(allowed))}
        disabled={busy || !!receipt || !!waiting}
      />
      <fieldset
        className="diagnostic-targets"
        disabled={busy || !!receipt || !!waiting}
      >
        <legend>{tr("Zielgeräte")}</legend>
        {available.length ? (
          available.map((d) => (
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
                  {d.last_seen && Date.now() - Date.parse(d.last_seen) < 90000
                    ? tr("Verbunden")
                    : tr("Offline · wartet auf Verbindung")}
                </small>
              </span>
            </label>
          ))
        ) : (
          <p>{tr("Kein Desktop freigegeben")}</p>
        )}
      </fieldset>
      <div className="inline-actions">
        <button
          className="primary"
          disabled={
            busy || (!receipt && (!!waiting || !selected.some(allowed)))
          }
          onClick={() => submit(selected.filter(allowed))}
        >
          {receipt
            ? tr("Übermittlung erneut prüfen")
            : tr("Systemstatus anfragen")}
        </button>
        {!!retry.length && (
          <button
            className="secondary"
            disabled={busy || !!receipt || !!waiting}
            onClick={() => submit(retry)}
          >
            {tr("Nur fehlgeschlagene oder abgelaufene Ziele erneut anfragen")}
          </button>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
      {batch && (
        <div
          className="diagnostic-results"
          role="region"
          aria-label={tr("Diagnoseergebnisse")}
          tabIndex={0}
        >
          <p role="status">
            {batch.actions.filter((a) => a.state === "completed").length} /{" "}
            {batch.actions.length} {tr("Abgeschlossen")}
          </p>
          <table>
            <caption>{tr("Letzte gemeinsame Diagnose")}</caption>
            <thead>
              <tr>
                {["Desktop", "Status", "CPU", "RAM", "Laufwerk"].map((t) => (
                  <th scope="col" key={t}>
                    {tr(t)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {batch.actions.map((a) => (
                <tr key={a.id}>
                  <th scope="row">
                    {devices.find((d) => d.id === a.device_id)?.name ??
                      "Desktop"}
                    {a.result && (
                      <small>
                        {new Date(a.result.measured).toLocaleString(locale())}
                      </small>
                    )}
                  </th>
                  <td>{state(a)} <button className="secondary" onClick={() => setInspecting(a.id)}>{tr("Fortschritt ansehen")}</button></td>
                  <td>{a.result?.cpu == null ? "—" : a.result.cpu + " %"}</td>
                  <td>
                    {a.result
                      ? `${gib(a.result.memory_used)} / ${gib(a.result.memory_total)}`
                      : "—"}
                  </td>
                  <td>
                    {a.result
                      ? `${gib(a.result.disk_used)} / ${gib(a.result.disk_total)}`
                      : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {batch?.actions.filter((a: any) => a.id === inspecting).map((a: any) => <ActionPanel key={a.id} action={a} operation={actionOperation(a)} name={devices.find(d => d.id === a.device_id)?.name ?? "Desktop"} busy={busy} error={error} onClose={() => setInspecting(null)} />)}
    </section>
  );
}
