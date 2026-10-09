import { useEffect, useRef, useState } from "react";
import { Brain, ShieldCheck, X } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

type Entry = { id: string; revision: number; title: string; body: string };
type Review = { available: number; pending: number; enabled: boolean; items: Entry[] };

export function MemoryReview({ disabled, changed }: { disabled: boolean; changed: () => void }) {
  const [data, setData] = useState<Review | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  async function refresh() {
    setError(""); setSelected([]); setBusy(true);
    try { setData(await api<Review>("/memory/review")); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  useEffect(() => {
    let active = true;
    const refreshCounts = async () => {
      if (open || document.hidden) return;
      try { const result = await api<Review>("/memory/review?include_items=false"); if (active) { setData(result); setError(""); } }
      catch (e) { if (active) setError((e as Error).message); }
    };
    void refreshCounts();
    const timer = setInterval(refreshCounts, 10000);
    return () => { active = false; clearInterval(timer); };
  }, [open]);
  useEffect(() => {
    if (open) dialog.current?.showModal();
    else dialog.current?.close();
  }, [open]);
  function close() { if (!busy) { setOpen(false); trigger.current?.focus(); } }
  async function approve() {
    if (!data || !selected.length) return;
    setBusy(true); setError("");
    try {
      await api("/memory/permissions", { confirmed: true, items: data.items.filter(r => selected.includes(r.id)).map(({ id, revision }) => ({ id, revision })) });
      setNotice(tr("Ausgewählte Erinnerungen für Lumen freigegeben."));
      setSelected([]); changed();
      setData(await api<Review>("/memory/review"));
    } catch (e) { setSelected([]); setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <>
    <section className="memory-readiness" aria-label={tr("Gedächtnis bereitstellen")}>
      <Brain size={20} aria-hidden="true" />
      <div><strong>{tr("Dein Gedächtnis auf dem Server")}</strong>
        <p>{data ? `${data.available} ${tr("freigegeben")} · ${data.pending} ${tr("noch nicht freigegeben")}` : tr("Wird geladen …")}</p>
        {data && !data.enabled && <p>{tr("Gedächtnis verwenden ist ausgeschaltet.")}</p>}
      </div>
      <button ref={trigger} disabled={disabled || busy} onClick={() => { setNotice(""); setOpen(true); void refresh(); }}>
        <ShieldCheck size={16} />{tr("Erinnerungen prüfen")}
      </button>
    </section>
    {!open && error && <p role="alert">{error}</p>}
    <dialog ref={dialog} className="memory-review-dialog" aria-labelledby="memory-review-title"
      onCancel={e => { e.preventDefault(); close(); }} onClose={() => setOpen(false)}>
      <header><h2 id="memory-review-title">{tr("Lumen Gedächtnis · Freigaben")}</h2>
        <button aria-label={tr("Schließen")} disabled={busy} onClick={close}><X size={18} /></button></header>
      <p>{tr("Diese Erinnerungen sind gespeichert, werden aber noch nicht für Antworten verwendet. Wähle die Inhalte, die Lumen auf dem Server nutzen darf.")}</p>
      <p className="muted">{tr("Die Auswahl gilt für die angezeigten Fassungen. Änderungen von einem anderen Gerät müssen erneut geprüft werden. Lokale Freigaben bleiben unabhängig.")}</p>
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      {busy && <p role="status">{tr("Wird geladen …")}</p>}
      {data && <fieldset disabled={busy}>
        <legend>{tr("Noch nicht für Lumen freigegeben")}</legend>
        {!!data.items.length && <label className="check"><input type="checkbox"
          checked={selected.length === data.items.length}
          onChange={e => setSelected(e.target.checked ? data.items.map(r => r.id) : [])} />
          {tr("Alle angezeigten auswählen")}</label>}
        <div className="memory-review-list">{data.items.map(entry => <article key={`${entry.id}:${entry.revision}`}>
          <label className="check"><input type="checkbox" checked={selected.includes(entry.id)}
            onChange={e => setSelected(e.target.checked ? [...selected, entry.id] : selected.filter(id => id !== entry.id))} />
            <strong>{entry.title}</strong></label>
          <details><summary>{tr("Inhalt prüfen")}</summary><p>{entry.body}</p></details>
        </article>)}</div>
        {!data.pending && <p>{tr("Keine Erinnerungen warten auf deine Freigabe.")}</p>}
        {data.pending > data.items.length && <p>{tr("Nach dieser Auswahl werden die nächsten Erinnerungen angezeigt.")}</p>}
      </fieldset>}
      <footer><button disabled={busy} onClick={() => void refresh()}>{tr("Neu laden")}</button>
        <button className="primary" disabled={busy || !selected.length || !!error} onClick={() => void approve()}>
          {tr("Auswahl für Lumen freigeben")} ({selected.length})
        </button></footer>
    </dialog>
  </>;
}
