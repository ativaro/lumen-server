import { useEffect, useRef } from "react";
import { tr } from "./i18n";

export function ProjectTrash({ open, restoring, title, busy, error, cancel, submit }: {
  open: boolean; restoring: boolean; title: string; busy: boolean; error: string;
  cancel: () => void; submit: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (open && !dialog.current?.open) dialog.current?.showModal();
    if (!open && dialog.current?.open) dialog.current.close();
  }, [open]);
  return <dialog ref={dialog} className="lp-editor" aria-label={tr(restoring ? "Lumen Projekte · Wiederherstellen" : "Lumen Projekte · Papierkorb")}
    onCancel={event => { event.preventDefault(); if (!busy) cancel(); }}>
    <form onSubmit={event => { event.preventDefault(); if (!busy) submit(); }}>
      <header><h2>{tr(restoring ? "Wiederherstellen" : "In den Papierkorb")}</h2></header>
      <p>{title}</p>
      <p className="muted">{tr(restoring ? "Originale und Zuordnungen bleiben erhalten. Automatische Starts werden nicht aktiviert." : "Originaldateien, Gespräche, Ergebnisse und Zuordnungen bleiben erhalten. Laufende Aufgaben müssen zuerst beendet werden.")}</p>
      {error && <p role="alert" className="error">{error}</p>}
      <footer className="lp-editor-actions">
        <button type="button" autoFocus disabled={busy} onClick={cancel}>{tr("Abbrechen")}</button>
        <button type="submit" disabled={busy}>{tr(restoring ? "Wiederherstellen" : "In den Papierkorb")}</button>
      </footer>
    </form>
  </dialog>;
}
