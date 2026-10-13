import { useEffect, useRef, useState } from "react";
import { BookCheck, X } from "lucide-react";
import { api, type Task } from "./api";
import { tr } from "./i18n";

export function LearnSolution({ task }: { task: Task }) {
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState((task.conversation_title ?? task.title).slice(0, 120));
  const [text, setText] = useState((task.result ?? "").slice(0, 16000));
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [proposal, setProposal] = useState<string | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (open) dialog.current?.showModal(); else dialog.current?.close(); }, [open]);
  function close() { if (!busy) { setOpen(false); trigger.current?.focus(); } }
  async function save() {
    if (busy || !confirmed || !title.trim() || !text.trim()) return;
    setBusy(true); setError("");
    try {
      let id = proposal;
      if (!id) {
        const result = await api<{ id: string }>(`/tasks/${task.id}/proposals`, {
          title: title.trim(), body: text, operation: "remember",
          memory_meta: { kind: "solution", verification: "user", automatic: false,
            source: `conversation:${task.conversation_id ?? task.id}`, evidence: "Manually reviewed and confirmed successful by the user" },
        });
        id = result.id; setProposal(id);
      }
      // An approval response can be lost. Re-read before retrying the same immutable proposal.
      const rows = await api<{ id: string; state: string }[]>(`/tasks/${task.id}/proposals`);
      if (!rows.some(row => row.id === id && row.state === "applied")) await api(`/proposals/${id}/approve`, {});
      setSaved(true); setOpen(false); trigger.current?.focus();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <>
    <button ref={trigger} className="text-button" disabled={saved} onClick={() => setOpen(true)}>
      <BookCheck size={16}/>{tr(saved ? "Lösungsweg gespeichert" : "Als Lösungsweg lernen …")}
    </button>
    <dialog ref={dialog} className="learn-solution-dialog" aria-labelledby="learn-solution-title"
      onCancel={e => { e.preventDefault(); close(); }} onClose={() => setOpen(false)}>
      <header><h2 id="learn-solution-title">{tr("Lumen · Lösungsweg lernen")}</h2>
        <button aria-label={tr("Schließen")} disabled={busy} onClick={close}><X size={18}/></button></header>
      <p>{tr("Prüfe den Lösungsweg: Wann hilft er, was wird benötigt, welche Schritte haben funktioniert? Entferne Zugangsdaten und einmalige Details.")}</p>
      <label>{tr("Name des Lösungswegs")}<input autoFocus value={title} maxLength={120} disabled={busy || !!proposal} onChange={e => setTitle(e.target.value)}/></label>
      <label>{tr("Lösungsweg")}<textarea rows={12} value={text} maxLength={16000} disabled={busy || !!proposal} onChange={e => setText(e.target.value)}/></label>
      <label className="check"><input type="checkbox" checked={confirmed} disabled={busy || !!proposal} onChange={e => setConfirmed(e.target.checked)}/>
        {tr("Ich habe diesen Lösungsweg geprüft und erfolgreich verwendet.")}</label>
      <p className="muted">{tr("Lumen kann ihn bei aktiviertem Gedächtnis wiederverwenden. Sync-Einstellungen und Freigaben für Werkzeuge gelten weiterhin. Bearbeiten und Vergessen findest du im Lumen-Gedächtnis.")}</p>
      {error && <p role="alert" className="error">{error}</p>}
      <footer><button disabled={busy} onClick={close}>{tr("Schließen")}</button>
        <button className="primary" disabled={busy || !confirmed || !title.trim() || !text.trim()} onClick={() => void save()}>
          {tr(busy ? "Wird gespeichert …" : "Lösungsweg speichern")}</button></footer>
    </dialog>
  </>;
}
