import { useEffect, useState } from "react";
import { api } from "./api";
import { isDesktopPresentation } from "./app-routes";
import { tr } from "./i18n";

/** What the server asks her, said the one way every plan says it: the question, the words themselves, what it adds as
 *  lines (label and text) and what her yes means. `together`: her yes may be given with the steps of the run
 *  (`task-steps.tsx`); `code`: the words are a command, shown as typed; `renewed` and `repeat` say which card she
 *  saw, and come back with her yes. */
export type Ask = { id: string; title: string; body: string; lines?: { label: string; text: string }[]; note?: string; together?: boolean; code?: boolean; renewed?: string; repeat?: string };

/** What she is shown before her yes: what the card adds, then the words themselves. */
export function AskText({ ask }: { ask: Ask }) {
  return <>
    {ask.lines?.map(line => <p key={line.label}><strong>{line.label}</strong>: <bdi>{line.text}</bdi></p>)}
    <pre className={ask.code ? undefined : "words"} tabIndex={0} aria-label={ask.title}>{ask.body}</pre>
  </>;
}

type Answer = (id: string, allow: boolean, repeat?: string, renewed?: string) => void;

/** The one card of everything Lumen asks her yes for, whatever it is: the plan says it, the card only shows it. */
export function ApprovalCard({ ask, writable, busy, answer }: { ask: Ask; writable: boolean; busy: boolean; answer: Answer }) {
  return <article className="panel approval-card">
    <h3>{ask.title}</h3>
    <AskText ask={ask} />
    {writable && <div className="inline-actions">
      {!!ask.body && <button className="primary" disabled={busy} onClick={() => answer(ask.id, true, ask.repeat, ask.renewed)}>{tr("Erlauben")}</button>}
      <button className="secondary" disabled={busy} onClick={() => answer(ask.id, false, ask.repeat)}>{tr("Nicht jetzt")}</button>
    </div>}
    {ask.note?.split("\n").map((part, index) => <p key={index} className="muted">{part}</p>)}
  </article>;
}

export function ToolApprovals({ task, writable, service, plans }: { task: string; writable: boolean; service?: boolean; plans?: string[] }) {
  const [rows, setRows] = useState<Ask[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let active = true;
    api<Ask[]>("/tasks/" + task + "/tool-approvals?repeat=true")
      .then(data => { if (active) setRows(data); })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [task, refresh]);

  async function answer(id: string, allow: boolean, repeat?: string, renewed?: string) {
    setBusy(true); setError(""); setMessage("");
    try {
      const result = await api<{ state: string }>("/tasks/" + task + "/approvals/tool/" + id, { allow, repeat, renewed });
      setRows(current => (current ?? []).filter(row => row.id !== id));
      setMessage(tr(result.state === "queued" ? "Erlaubt. Der Auftrag geht weiter." : "Abgelehnt."));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); setRefresh(value => value + 1); }
  }

  return <>
    {error && <p role="alert" className="error">{error}</p>}
    {message && <p role="status">{message}</p>}
    {writable && plans?.map((id, index) => <a className="secondary" key={id}
      href={"/?app=infrastructure&plan=" + encodeURIComponent(id)}>{tr("Plan ansehen")}{plans.length > 1 ? " " + (index + 1) : ""}</a>)}
    {service && writable &&
      <a href="/?app=settings&section=connections#service-requests">{tr("Dienstanfrage prüfen")}</a>}
    {isDesktopPresentation() && rows?.length === 0 && !message && !service && !plans?.length &&
      <p role="status">{tr("Diesen Schritt erlaubst du in Lumen im Browser.")}</p>}
    {rows?.map(row => <ApprovalCard key={row.id} ask={row} writable={writable} busy={busy} answer={answer} />)}
  </>;
}
