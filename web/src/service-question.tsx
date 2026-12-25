import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { api, onServiceQuestion } from "./api";
import { tr } from "./i18n";
import { ApprovalCard, type Ask } from "./tool-approval";

/** A connected service asks in the middle of an app's call (`rust/src/service_questions.rs`). One host shows its card
 *  over whatever app she is in; no app does anything for it. */
type Open = { ask: Ask; done: (answered: boolean) => void };
let add: ((open: Open) => void) | undefined;

/** True once her answer is with the server; false if she said „Nicht jetzt“ or put it away. */
const askPerson = (ask: Ask) => new Promise<boolean>(done => add ? add({ ask, done }) : done(false));

/** The card of a question that waits for background work, opened from its Mitteilung. */
export const openQuestion = async (id: string) => askPerson(await api<Ask>("/service-questions/" + id));

export function ServiceQuestions() {
  const [queue, setQueue] = useState<Open[]>([]);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const current = queue[0];
  useEffect(() => {
    add = open => setQueue(rows => [...rows, open]);
    onServiceQuestion(question => askPerson(question as Ask));
    return () => { add = undefined; onServiceQuestion(undefined); };
  }, []);
  // Over everything, also over a dialog she clicked in.
  useEffect(() => { if (current) dialog.current?.showModal(); }, [current]);
  if (!current) return null;

  function close(answered: boolean) {
    // Closed, not only taken away: the focus goes back to where she was.
    dialog.current?.close();
    current.done(answered);
    setError("");
    setQueue(rows => rows.slice(1));
  }
  async function answer(id: string, allow: boolean, _repeat?: string, _renewed?: string, values?: Record<string, unknown>[]) {
    setBusy(true); setError("");
    try { await api("/service-questions/" + id, { allow, values }); close(allow); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  return <dialog key={current.ask.id} ref={dialog} className="service-question" aria-label={current.ask.title}
    onCancel={event => { event.preventDefault(); if (!busy) close(false); }}>
    <header><button type="button" aria-label={tr("Schließen")} title={tr("Schließen")} disabled={busy} onClick={() => close(false)}><X size={18}/></button></header>
    {error && <p role="alert" className="error">{error}</p>}
    <ApprovalCard ask={current.ask} writable busy={busy} answer={answer} />
  </dialog>;
}
