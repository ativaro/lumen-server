import { useEffect, useRef, useState } from "react";
import { ChevronDown } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import type { Doc } from "./knowledge";
import { Menu, menuBelow, type MenuTarget } from "./menu";

type Template = {key: string; title: string; id: string | null; revision: number | null};
export function NoteCapture({disabled, collection, created, failed}: {disabled: boolean; collection: string; created: (doc: Doc) => void; failed: (message: string) => void}) {
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [rows, setRows] = useState<Template[]>([]), [choice, setChoice] = useState("project"), [title, setTitle] = useState(""), [query, setQuery] = useState("");
  const [menu, setMenu] = useState<MenuTarget | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const templateTime = useRef(new Date());
  const attempt = useRef<{signature: string; id: string} | null>(null);
  useEffect(() => { if (open) dialog.current?.showModal(); else dialog.current?.close(); }, [open]);
  useEffect(() => {
    if (!open) return;
    const c = new AbortController();
    const timer = setTimeout(() => {
      api<Template[]>("/note-templates?q="+encodeURIComponent(query), undefined, undefined, c.signal)
        .then(setRows).catch(e => { if (!c.signal.aborted) setError(e.message); });
    }, 200);
    return () => { c.abort(); clearTimeout(timer); };
  }, [open, query]);
  async function run(fn: () => Promise<Doc>) {
    if (disabled || busy) return;
    setBusy(true); setError("");
    try { const doc = await fn(); created(doc); setOpen(false); }
    catch (e) { if (open) setError((e as Error).message); else failed((e as Error).message); }
    finally { setBusy(false); }
  }
  return <>
    <button className="primary" data-lumen-notes-busy={busy || open} disabled={disabled || busy} aria-haspopup="menu" aria-expanded={!!menu}
      aria-label={tr("Weitere Arten: Tagesnotiz, Aus Vorlage")} title={tr("Weitere Arten: Tagesnotiz, Aus Vorlage")}
      onClick={e => setMenu(menuBelow("new", e.currentTarget))}><ChevronDown size={14}/></button>
    {menu && <Menu target={menu} label={tr("Weitere Arten: Tagesnotiz, Aus Vorlage")} close={() => setMenu(null)}>
      <button role="menuitem" onClick={() => void run(() => {
        const now = new Date(), day = [now.getFullYear(), String(now.getMonth()+1).padStart(2,"0"), String(now.getDate()).padStart(2,"0")].join("-");
        return api<Doc>("/notes/daily", {day});
      })}>{tr("Tagesnotiz")}</button>
      <button role="menuitem" onClick={() => { setError(""); templateTime.current = new Date(); attempt.current = null; setOpen(true); }}>{tr("Aus Vorlage …")}</button>
    </Menu>}
    <dialog ref={dialog} onCancel={e => { if (busy) e.preventDefault(); else setOpen(false); }} aria-labelledby="note-template-title">
      <form onSubmit={e => { e.preventDefault(); void run(async () => {
        const selected = rows.find(row => row.key === choice);
        if (!selected) throw Error(tr("Bitte eine Vorlage wählen."));
        const now = templateTime.current, local = new Date(now.getTime()-now.getTimezoneOffset()*60000).toISOString().slice(0,19);
        const draft = await api<{title: string; body: string}>("/note-drafts/template", {title, now: local, builtin: selected.id ? null : selected.key, source_id: selected.id, revision: selected.revision});
        const payload = {...draft, kind:"note", collection};
        const signature = JSON.stringify(payload);
        if (attempt.current?.signature !== signature) attempt.current = {signature, id: crypto.randomUUID()};
        return api<Doc>("/documents", {...payload, operation_id: attempt.current.id});
      }); }}>
        <h2 id="note-template-title">{tr("Notiz aus Vorlage")}</h2>
        <p>{tr("Eigene Vorlagen sind Notizen in der Sammlung „Vorlagen“. Das Original bleibt erhalten.")}</p>
        <label>{tr("Titel")}<input required maxLength={200} value={title} disabled={busy} onChange={e=>setTitle(e.target.value)}/></label>
        <label>{tr("Vorlagen finden")}<input maxLength={200} value={query} disabled={busy} onChange={e=>setQuery(e.target.value)}/></label>
        <label>{tr("Vorlage")}<select value={choice} disabled={busy} onChange={e=>setChoice(e.target.value)}>{rows.map(row=><option key={row.key} value={row.key}>{row.title}</option>)}</select></label>
        {rows.length >= 102 && <p>{tr("Verfeinere die Suche, um weitere Vorlagen zu finden.")}</p>}
        {error && <p role="alert">{error}</p>}
        <div className="inline-actions"><button type="button" disabled={busy} onClick={()=>setOpen(false)}>{tr("Abbrechen")}</button><button disabled={disabled || busy || !title.trim() || !rows.some(row=>row.key===choice)}>{tr("Notiz anlegen")}</button></div>
      </form>
    </dialog>
  </>;
}
