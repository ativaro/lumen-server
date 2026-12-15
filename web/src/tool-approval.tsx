import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Preview = { id: string; tool: string; body: string; device_name: string; chat?: string | null; repeat?: string };
export function ToolApprovals({ task, writable }: { task: string; writable: boolean }) {
  const [rows, setRows] = useState<Preview[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let active = true;
    api<Preview[]>("/tasks/" + task + "/tool-approvals?repeat=true")
      .then(data => { if (active) setRows(data); })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [task, refresh]);

  async function answer(id: string, allow: boolean, repeat?: string) {
    setBusy(true); setError(""); setMessage("");
    try {
      const result = await api<{ state: string }>("/tasks/" + task + "/approvals/tool/" + id, { allow, repeat });
      setRows(current => (current ?? []).filter(row => row.id !== id));
      setMessage(tr(result.state === "queued" ? "Erlaubt. Der Auftrag geht weiter." : "Abgelehnt."));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); setRefresh(value => value + 1); }
  }

  return <>
    {error && <p role="alert" className="error">{error}</p>}
    {message && <p role="status">{message}</p>}
    {rows?.length === 0 && writable && !error && !message &&
      <a href="/?app=settings&section=connections#service-requests">{tr("Anfragen und Freigaben")}</a>}
    {rows?.map(row => row.repeat ? <article key={row.id} className="panel approval-card">
      <h3>{tr("Weitere Änderung erlauben?")}</h3>
      <p>{tr("Bereits ausgeführt")} · <bdi>{row.tool}</bdi></p>
      <pre tabIndex={0} aria-label={tr("Neue Angaben")}>{row.body}</pre>
      {writable && <div className="inline-actions">
        {row.body && <button className="primary" disabled={busy} onClick={() => answer(row.id, true, row.repeat)}>{tr("Einmal erlauben")}</button>}
        <button disabled={busy} onClick={() => answer(row.id, false, row.repeat)}>{tr("Ablehnen")}</button>
      </div>}
      <p className="muted">{tr("Nach der Unterbrechung könnte sich die Änderung wiederholen. Deine Erlaubnis gilt nur für die Angaben oben.")}</p>
      <p className="muted">{tr("Vorheriger Beleg")} · <bdi>{row.repeat}</bdi></p>
    </article> : row.chat ? <article key={row.id} className="panel approval-card">
      <h3>{tr("Nachricht in „{0}“ senden?").replace("{0}", () => row.device_name)}</h3>
      <pre className="words" tabIndex={0} aria-label={tr("Nachricht")}>{row.body}</pre>
      {writable && <div className="inline-actions">
        <button className="primary" disabled={busy} onClick={() => answer(row.id, true)}>{tr("Einmal erlauben")}</button>
        <button disabled={busy} onClick={() => answer(row.id, false)}>{tr("Ablehnen")}</button>
      </div>}
      <p className="muted">{tr("Mit deiner Erlaubnis steht genau dieser Text in deinem Namen im Chat, als von Lumen geschrieben.")}</p>
    </article> : <article key={row.id} className="panel approval-card">
      <h3>{tr(row.tool === "lumen_files_transfer" ? "Dateiübertragung auf deinem Rechner erlauben?" : "Befehl auf deinem Rechner erlauben?")}</h3>
      <p>{tr("Rechner")}: <strong>{row.device_name}</strong></p>
      <pre tabIndex={0} aria-label={tr(row.tool === "lumen_files_transfer" ? "Datei" : "Befehl")}>{row.body}</pre>
      {writable && <div className="inline-actions">
        {!!row.body && <button className="primary" disabled={busy} onClick={() => answer(row.id, true)}>{tr("Für diesen Auftrag erlauben")}</button>}
        <button disabled={busy} onClick={() => answer(row.id, false)}>{tr("Ablehnen")}</button>
      </div>}
      <p className="muted">{tr("Niemand schaut zu, und Lumen hat Fremdes gelesen. Deine Erlaubnis gilt für alle weiteren Befehle und Dateiübertragungen dieses Auftrags, auch auf anderen deiner Rechner.")}</p>
    </article>)}
  </>;
}
