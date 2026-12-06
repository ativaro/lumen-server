import { useEffect, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { api } from "./api";
import { tr } from "./i18n";

type FileInput = { name: string; path: string; sha256: string; bytes: number };
type Effect = {
  id: string;
  device_name: string;
  selection: { action: { operation: "command"; command: string } };
  snapshot: { directory: string; files: FileInput[] };
};
type Decision = Effect & { fingerprint: string };
type Previous = Effect & { state: string; time: string };
type Result = { state: string; stdout: string; stderr: string; truncated: boolean };
type View = { pending: Decision[]; history: Previous[]; outputs: { id: string; result: Result }[] };

const states: Record<string, string> = {
  completed: "Ausgeführt", failed: "Fehlgeschlagen", changed: "Die Freigabe oder die Eingabe hat sich geändert.",
  unknown: "Ausgang unklar", pending: "Wartet auf den Rechner", expired: "Abgelaufen", claimed: "In Arbeit", declined: "Abgelehnt",
};

// Preserve the difference between a literal escape and an invisible character. A command also marks each of its
// line breaks, which a wrapped line cannot be taken for; output keeps its own lines and tabs.
function visible(text: string, output = false) {
  return text.replace(/[\\\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, c =>
    output && (c === "\n" || c === "\t") ? c :
    c === "\\" ? "\\\\" : "\\u{" + c.codePointAt(0)!.toString(16).toUpperCase() + "}" + (c === "\n" ? "\n" : ""));
}

function Description({ row }: { row: Effect }) {
  return <dl>
    <dt>{tr("Rechner")}</dt><dd>{visible(row.device_name)}</dd>
    <dt>{tr("Arbeitsordner")}</dt><dd>{visible(row.snapshot.directory)}</dd>
    <dt>{tr("Befehl")}</dt><dd><pre>{visible(row.selection.action.command)}</pre></dd>
    <dt>{tr("Bestätigte Eingaben")}</dt>
    <dd>{row.snapshot.files.length ? <ul>{row.snapshot.files.map(file => <li key={file.path}>
      {visible(file.path)} · {file.bytes} B
      <details><summary>SHA-256</summary><code>{file.sha256}</code></details>
    </li>)}</ul> : tr("Keine Dateien")}</dd>
  </dl>;
}

function CommandOutput({ result }: { result: Result }) {
  return <details>
    <summary>{tr("Befehlsausgabe")}</summary>
    {result.stdout && <pre>{visible(result.stdout, true)}</pre>}
    {result.stderr && <><h4>{tr("Fehlerausgabe")}</h4><pre>{visible(result.stderr, true)}</pre></>}
    {!result.stdout && !result.stderr && <p>{tr("Keine Ausgabe")}</p>}
    {result.truncated && <p>{tr("Die Ausgabe hat die Längengrenze erreicht.")}</p>}
  </details>;
}

/** `decisions`, when set, is where a decision that waits is placed: the conversation shows it above the person's
 * message, and keeps what already happened below it. */
export function ComputerEffects({ task, revision, writable, decisions }: { task: string; revision: number; writable: boolean; decisions?: HTMLElement | null }) {
  const [view, setView] = useState<View | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const reload = () => setRefresh(previous => previous + 1);

  useEffect(() => {
    const abort = new AbortController();
    setError("");
    setLoading(true);
    api<View>("/tasks/" + task + "/tool-approvals?view=effects", undefined, "GET", abort.signal)
      .then(result => { if (!abort.signal.aborted) setView(result); })
      .catch((cause: Error) => { if (!abort.signal.aborted) { setView(null); setError(cause.message); } })
      .finally(() => { if (!abort.signal.aborted) setLoading(false); });
    return () => abort.abort();
  }, [task, revision, refresh]);

  async function answer(row: Decision, allow: boolean) {
    setBusy(true);
    setError("");
    try {
      await api("/tasks/" + task + "/approvals/tool/" + row.id, { allow, fingerprint: row.fingerprint });
      setView(null);
      reload();
    } catch (cause) {
      setView(null);
      setError((cause as Error).message);
    } finally { setBusy(false); }
  }

  const place = (content: ReactNode) => decisions ? createPortal(content, decisions) : content;
  if (!view) return place(<section aria-label={tr("Handlungen am Rechner")}>
    {error && <div role="alert">{error} <button type="button" onClick={() => setError("")}>{tr("Meldung schließen")}</button></div>}
    {loading ? <p role="status">{tr("Rechnerhandlung wird geladen …")}</p>
      : <button type="button" onClick={reload}>{tr("Rechnerhandlung erneut laden")}</button>}
  </section>);

  const history = view.history.map(row => {
    const result = view.outputs.find(output => output.id === row.id)?.result;
    return <article className="panel" key={row.id}>
      <h3>{tr(states[row.state] ?? "Ausgang unklar")}</h3>
      <time dateTime={row.time}>{new Date(row.time).toLocaleString()}</time>
      <details open={view.pending.length > 0}><summary>{tr("Vorherige Handlung")}</summary><Description row={row}/></details>
      {result && <CommandOutput result={result}/>}
      {!result && ["unknown", "pending", "claimed"].includes(row.state) &&
        <button type="button" disabled={busy || loading} onClick={reload}>{tr("Status aktualisieren")}</button>}
    </article>;
  });
  const pending = view.pending.map(row => <article className="panel approval-card" key={row.id}>
    <h3>{tr("Befehl am Rechner prüfen")}</h3>
    <Description row={row}/>
    <p>{tr("Der Befehl arbeitet in einer temporären Kopie ohne Netzwerk. Du und Lumen sehen die Ausgabe; sie geht an deinen Modellanbieter. Zeitlimit: 30 Sekunden.")}</p>
    <details><summary>{tr("Verfügbare Programme")}</summary><code>bash, cat, wc, head, ls, sort, sleep, true</code></details>
    {writable && <div className="inline-actions">
      <button className="primary" disabled={busy || loading} onClick={() => answer(row, true)}>{tr("Einmal erlauben")}</button>
      <button disabled={busy || loading} onClick={() => answer(row, false)}>{tr("Ablehnen")}</button>
    </div>}
  </article>);
  const region = (content: ReactNode) => <section className="computer-effects" aria-label={tr("Handlungen am Rechner")} aria-busy={loading}>{content}</section>;
  if (!decisions) return region([history, pending]);
  return <>
    {!!history.length && region(history)}
    {!!pending.length && place(region(pending))}
  </>;
}
