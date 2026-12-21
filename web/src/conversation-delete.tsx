import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, type Task } from "./api";
import { tr } from "./i18n";

/** A portal keeps the confirmation outside the narrow navigation popover. */
export function ConversationDelete({ task, cancel, deleted }: {
  task: Task; cancel: () => void; deleted: (id: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  useEffect(() => {
    const element = dialog.current!, previous = document.activeElement as HTMLElement | null;
    element.showModal();
    return () => {
      element.close();
      // Opening the modal closes the narrow app popover and removes its list.
      if (previous?.isConnected && previous.getClientRects().length) previous.focus();
      else document.querySelector<HTMLButtonElement>(".panorama-menu")?.focus();
    };
  }, []);
  return createPortal(<dialog ref={dialog} className="context-dialog conversation-delete-dialog"
    aria-label={tr("Gespräch löschen?")}
    onCancel={event => { event.preventDefault(); if (!busy) cancel(); }}>
    <form onSubmit={async event => {
      event.preventDefault();
      if (busy) return;
      setBusy(true); setError("");
      try {
        await api("/conversations/" + task.conversation_id, undefined, "DELETE");
        deleted(task.conversation_id!);
      } catch (e) { setError((e as Error).message); setBusy(false); }
    }}>
      <h2>{tr("Gespräch löschen?")}</h2>
      <p>{task.title}</p>
      <p>{tr("Das ganze Gespräch verschwindet aus Liste und Suche. Gespeicherte Gedächtnis-Einträge und Dateien bleiben erhalten.")}</p>
      {error && <p role="alert" className="error">{error}</p>}
      <footer>
        <button type="button" autoFocus disabled={busy} onClick={cancel}>{tr("Abbrechen")}</button>
        <button type="submit" disabled={busy}>{tr(busy ? "Wird gelöscht …" : "Löschen")}</button>
      </footer>
    </form>
  </dialog>, document.body);
}
