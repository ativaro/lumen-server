import { useRef, useState, type ReactNode } from "react";
import { Languages, ArrowLeft } from "lucide-react";
import type { Space } from "./api";
import { Translate } from "./translate";
import { tr } from "./i18n";
import "./context-translation.css";

export function ContextTranslation({ space, source, children }: {
  space: Space; source: string; children: ReactNode;
}) {
  const content = useRef<HTMLDivElement>(null), dialog = useRef<HTMLDialogElement>(null);
  const [selection, setSelection] = useState(""), [draft, setDraft] = useState("");
  function capture() {
    const selected = window.getSelection();
    setSelection(selected && content.current?.contains(selected.anchorNode) && content.current.contains(selected.focusNode)
      ? selected.toString().slice(0, 18001) : "");
  }
  return <>
    <div ref={content} onMouseUp={capture} onKeyUp={capture}>{children}</div>
    <div className="inline-actions"><button className="secondary" disabled={!selection.trim() || selection.length > 18000 || space.role === "reader"}
      onClick={() => { setDraft(selection); dialog.current?.showModal(); }}><Languages size={17}/>{tr("Auswahl übersetzen")}</button>
      <small>{tr("Text markieren und übersetzen. Das Original bleibt unverändert.")}</small></div>
    <dialog ref={dialog} className="context-translation" aria-label={tr("Text übersetzen")}>
      <button className="secondary" onClick={() => dialog.current?.close()}><ArrowLeft size={17}/>{tr("Zurück zur Quelle")}</button>
      <p className="muted">{source}</p>
      {draft && <Translate key={draft} space={space} initialText={draft} />}
    </dialog>
  </>;
}
