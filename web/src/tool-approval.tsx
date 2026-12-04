import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Preview = { id: string; operation: string; device: string; device_name: string; owner_name: string; revision: string | null };
const labels: Record<string, string> = {
  "restart-watch": "Wächter neu starten",
  "restart-jobs": "Auftragsdienst neu starten",
  "update-apply": "Geprüftes Update einspielen",
};
export function ToolApprovals({ task, writable, hasEffects, waitsForService }: { task: string; writable: boolean; hasEffects?: boolean; waitsForService?: boolean }) {
  const [rows, setRows] = useState<Preview[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let active = true;
    api<Preview[]>("/tasks/" + task + "/tool-approvals")
      .then(data => { if (active) setRows(data); })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [task, refresh]);

  async function answer(id: string, allow: boolean) {
    setBusy(true); setError(""); setMessage("");
    try {
      const result = await api<{ state: string }>("/tasks/" + task + "/approvals/tool/" + id, { allow });
      setRows(current => (current ?? []).filter(row => row.id !== id));
      const messages: Record<string, string> = {
        queued: "Erlaubt. Der Rechner kann den Auftrag jetzt abholen.",
        unreachable: "Der Rechner war nicht erreichbar. Ein neuer Versuch braucht deine Erlaubnis.",
        declined: "Abgelehnt.",
        changed: "Die Freigabe oder der geprüfte Stand hat sich geändert. Bitte erneut prüfen.",
      };
      setMessage(tr(messages[result.state] ?? "Bitte den Auftragsstatus prüfen."));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); setRefresh(value => value + 1); }
  }

  return <>
    {error && <p role="alert" className="error">{error}</p>}
    {message && <p role="status">{message}</p>}
    {/* A run with commands waits for their cards; the link stays for a request of a service. */}
    {rows?.length === 0 && (!hasEffects || waitsForService) && writable && !error && !message &&
      <a href="/?app=settings&section=connections#service-requests">{tr("Anfragen und Freigaben")}</a>}
    {rows?.map(row => {
      const label = Object.hasOwn(labels, row.operation) ? labels[row.operation] : "";
      const complete = !!label && !!row.device_name && !!row.device && !!row.owner_name &&
        (row.operation === "update-apply" ? /^[a-f0-9]{40}$/.test(row.revision ?? "") : row.revision === null);
      return <article key={row.id} className="panel approval-card">
        <h3>{tr(label || "Wartungsanfrage prüfen")}</h3>
        <dl>
          <dt>{tr("Rechner")}</dt><dd>{row.device_name}
            <details><summary>{tr("Gerätekennung")}</summary><code>{row.device}</code></details></dd>
          <dt>{tr("Besitzer")}</dt><dd>{row.owner_name}</dd>
          {row.revision && <><dt>{tr("Geprüfte Version")}</dt><dd><code>{row.revision}</code></dd></>}
        </dl>
        {writable && <div className="inline-actions">
          {complete && <button className="primary" disabled={busy} onClick={() => answer(row.id, true)}>{tr("Einmal erlauben")}</button>}
          <button disabled={busy} onClick={() => answer(row.id, false)}>{tr("Ablehnen")}</button>
        </div>}
      </article>;
    })}
  </>;
}

export { ComputerEffects } from "./computer-effects";
