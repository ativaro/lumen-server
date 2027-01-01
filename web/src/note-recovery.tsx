import { useEffect, useRef, useState } from "react";
import { History, RotateCcw, Trash2, X } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import type { Doc } from "./knowledge";
import { splitNote } from "./note-rich-document";
import { usePurge } from "./purge";

export type RecoveryLocation = { kind: string; id: string; revision?: number };
type Row = { id?: string; revision: number; title: string; updated: string; writer?: string; lumen?: boolean; can_write?: boolean; restorable?: boolean; body?: string };
type Props = {
  location: RecoveryLocation;
  note: Doc | null;
  select: (location: RecoveryLocation) => void;
  close: () => void;
  restored: (next: Doc) => void;
};

/** Who wrote a version, where that was not she herself: "Anna", "Lumen" or "Lumen für Anna". */
const who = (row: Row) => row.lumen ? " · " + (row.writer ? tr("Lumen für {name}").replace("{name}", row.writer) : "Lumen")
  : row.writer ? " · " + row.writer : "";

export function NoteRecovery({ location, note, select, close, restored }: Props) {
  const trash = location.kind === "note_trash";
  const endpoint = trash ? "/notes/trash?writable=true" : "/notes/" + location.id + "/versions";
  const selection = trash ? location.id : String(location.revision ?? "");
  const key = (row: Row) => trash ? row.id! : String(row.revision);
  const dialog = useRef<HTMLDialogElement>(null);
  const writing = useRef(false);
  const mounted = useRef(false);
  const [rows, setRows] = useState<Row[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [page, setPage] = useState(0);
  const [generation, setGeneration] = useState(0);
  const [base, setBase] = useState<{generation: number; revision: number} | null>(null);
  const baseRevision = base?.generation === generation ? base.revision : null;
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [failed, setFailed] = useState(false);
  const [detail, setDetail] = useState<Row | null>(null);
  const selected = rows.find(row => key(row) === selection);
  const preview = trash ? selected : detail?.revision === location.revision ? detail : null;
  const initialSelection = useRef(selection);
  const purge = usePurge("notes", () => {
    select({kind:location.kind, id:""});
    initialSelection.current = "";
    setPage(0); setGeneration(n => n+1);
  });
  useEffect(() => {
    dialog.current?.showModal();
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    async function read() {
      setLoading(true);
      setError("");
      setFailed(false);
      if (!trash && page === 0) {
        const current = await api<Doc>("/documents/" + location.id, undefined, "GET", controller.signal);
        if (!current.can_write) throw new Error(tr("Für diese Notiz fehlt das Schreibrecht."));
        setBase({generation, revision:current.revision});
      }
      let offset = page;
      const items: Row[] = [];
      for (;;) {
        const path = endpoint + (trash ? "&" : "?") + "offset=" + offset;
        const batch = await api<Row[]>(path, undefined, "GET", controller.signal);
        items.push(...batch.filter(row => !trash || row.can_write === true));
        offset += batch.length;
        const more = batch.length === 100 && offset <= 5000;
        if (!more || page > 0 || !initialSelection.current || items.some(row => key(row) === initialSelection.current)) {
          setNext(more ? offset : null);
          break;
        }
      }
      setRows(existing => page ? [...existing, ...items] : items);
    }
    void read().catch((e: Error) => {
      if (!controller.signal.aborted) { setError(e.message); setFailed(true); }
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [endpoint, trash, page, generation]);
  useEffect(() => {
    setDetail(null);
    if (trash || !baseRevision || !location.revision) return;
    const controller = new AbortController();
    async function previewVersion() {
      const current = await api<Doc>("/documents/" + location.id, undefined, "GET", controller.signal);
      if (!current.can_write) throw new Error(tr("Für diese Notiz fehlt das Schreibrecht."));
      return api<Row>(endpoint + "/" + location.revision, undefined, "GET", controller.signal);
    }
    void previewVersion().then(setDetail).catch((e: Error) => { if (!controller.signal.aborted) { setError(e.message); setFailed(true); } });
    return () => controller.abort();
  }, [trash, endpoint, location.revision, baseRevision, generation]);

  async function restore() {
    if (writing.current || !preview || failed) return;
    const id = trash ? selected?.id : note?.id;
    const revision = trash ? selected?.revision : baseRevision;
    if (!id || !revision || !(trash ? selected?.can_write && selected.restorable : note?.can_write)) return;
    writing.current = true;
    setBusy(true);
    setError("");
    try {
      const doc = await api<Doc>("/notes/" + id + "/restore", {revision, ...(trash ? {} : {version: preview.revision})});
      if (mounted.current) restored(doc);
    } catch (e) {
      if (mounted.current) { setError((e as Error).message); setFailed(true); }
    } finally {
      writing.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  const title = tr(trash ? "Papierkorb" : "Frühere Versionen");
  return <><dialog ref={dialog} className="note-recovery" aria-labelledby="note-recovery-title"
    data-lumen-notes-busy={busy} onCancel={event => {event.preventDefault(); if (!busy) close();}}>
    <header><h2 id="note-recovery-title">{trash ? <Trash2/> : <History/>}{title}</h2>
      {trash && rows.length > 0 && <button type="button" className="note-recovery-empty" disabled={busy || loading}
        onClick={() => void purge.ask({all:true})}>{tr("Papierkorb leeren")}</button>}
      <button type="button" aria-label={tr("Schließen")} disabled={busy} onClick={close}><X size={18}/></button></header>
    {error && <div role="alert" className="note-recovery-error">{error}
      <button type="button" onClick={() => setError("")} aria-label={tr("Meldung schließen")}><X size={16}/></button></div>}
    {failed && <button type="button" onClick={() => {setPage(0); setGeneration(n => n+1);}}>{tr("Erneut laden")}</button>}
    <div className="note-recovery-body"><nav aria-label={title} aria-busy={loading}>
      {!rows.length && !failed && <p role="status">{loading ? tr("Wird geladen …") : tr(trash ? "Der Papierkorb ist leer." : "Keine früheren Versionen vorhanden.")}</p>}
      {rows.map(row => <button type="button" key={key(row)} disabled={busy}
        aria-current={selection === key(row) ? "true" : undefined}
        onClick={() => {setError(""); select(trash ? {kind:location.kind, id:row.id!} : {...location, revision:row.revision});}}>
        <strong>{row.title}</strong><small>{new Date(row.updated).toLocaleString(locale())} · {tr("Version")} {row.revision}{who(row)}</small></button>)}
      {next !== null && <button type="button" disabled={busy || loading} onClick={() => setPage(next)}>{tr("Weitere laden")}</button>}
    </nav><section aria-label={tr("Vorschau")}>
      {preview ? <><h3>{preview.title}</h3><div className="note-recovery-text">{splitNote(preview.body || "").body}</div>
        <button className="primary" type="button" disabled={busy || failed || (trash ? !selected?.restorable : !baseRevision || preview.revision === baseRevision)} onClick={restore}>
          <RotateCcw size={16}/>{tr(trash ? "Wiederherstellen" : "Diese Version wiederherstellen")}</button>
        {trash && <button type="button" disabled={busy || loading} onClick={() => void purge.ask({ids:[selected!.id!]})}>
          <Trash2 size={16}/>{tr("Endgültig löschen")}</button>}</>
      : !loading && !error && <p>{tr(selection ? "Keine Vorschau verfügbar." : trash ? "Wähle eine gelöschte Notiz." : "Wähle eine Version.")}</p>}
    </section></div>
  </dialog>{purge.dialog}</>;
}
