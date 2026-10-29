import { useRef, useState, type ReactNode } from "react";
import { Languages, ArrowLeft } from "lucide-react";
import { Translate } from "./translate";
import { tr } from "./i18n";
import "./context-translation.css";

export function ContextTranslation({ canCreate, source, children, unavailable }: {
  canCreate: boolean; source: string; children: ReactNode; unavailable?: string;
}) {
  const content = useRef<HTMLDivElement>(null), dialog = useRef<HTMLDialogElement>(null);
  const [selection, setSelection] = useState(""), [draft, setDraft] = useState("");
  function capture() {
    const selected = window.getSelection();
    setSelection(selected && content.current?.contains(selected.anchorNode) && content.current.contains(selected.focusNode)
      ? selected.toString().slice(0, 18001) : "");
  }
  return <>
    <div ref={content} onMouseUp={capture} onKeyUp={capture} onLoadCapture={event => {
      if (!(event.target instanceof HTMLIFrameElement)) return;
      try {
        const doc = event.target.contentDocument;
        doc?.addEventListener("selectionchange", () => setSelection(doc.getSelection()?.toString().slice(0, 18001) || ""));
      } catch { /* Foreign previews do not expose their selection. */ }
    }}>{children}</div>
    <div className="inline-actions"><button className="secondary" disabled={!selection.trim() || selection.length > 18000 || !canCreate}
      onClick={() => { setDraft(selection); dialog.current?.showModal(); }}><Languages size={17}/>{tr("Auswahl mit Lumen Compose bearbeiten")}</button>
      <small>{unavailable || tr("Text markieren und übersetzen. Das Original bleibt unverändert.")}</small></div>
    <dialog ref={dialog} className="context-translation" aria-label="Lumen Compose">
      <button className="secondary" onClick={() => dialog.current?.close()}><ArrowLeft size={17}/>{tr("Zurück zur Quelle")}</button>
      <p className="muted">{source}</p>
      {draft && <Translate key={draft} canCreate={canCreate} initialText={draft} />}
    </dialog>
  </>;
}
