import { tr } from "./i18n";
import { useEffect, useRef, useState } from "react";
import { Paperclip, X } from "lucide-react";
import { api } from "./api";
export type Attachment = {
  id: string;
  kind: "note" | "file" | "conversation";
  revision: number;
  mode: "reference" | "copy";
  title: string;
};
type Source = Attachment & {supported: boolean; inspectable?: boolean; reason: string};
export function ContextPicker({
  value,
  change,
  maxItems = 20,
  completeCopies = false,
}: {
  value: Attachment[];
  change: (value: Attachment[]) => void;
  maxItems?: number | null;
  completeCopies?: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const [rows, setRows] = useState<Source[]>([]),
    [next, setNext] = useState<number | null>(null),
    [selected, setSelected] = useState<(Attachment & { text: string; truncated?: boolean }) | null>(
      null,
    ),
    [mode, setMode] = useState<"reference" | "copy">("reference"),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  function close() {
    request.current?.abort();
    dialog.current?.close();
  }
  async function load(offset = 0) {
    request.current?.abort();
    const controller = new AbortController(); request.current = controller;
    setError("");
    setSelected(null);
    setBusy(true);
    try {
      const page = await api<{items: Source[]; next_offset: number | null}>(`/context/sources?offset=${offset}`, undefined, undefined, controller.signal);
      if (!controller.signal.aborted) {
        setRows(old => offset ? [...old, ...page.items] : page.items);
        setNext(page.next_offset);
      }
    } catch (e) {
      if (!controller.signal.aborted) setError((e as Error).message);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return (
    <>
      <button
        type="button"
        className="composer-tool"
        aria-label={tr("Kontext anhängen")}
        onClick={() => { dialog.current?.showModal(); void load(); }}
      >
        <Paperclip size={20} />
        {value.length > 0 && <small>{value.length}</small>}
      </button>
      <dialog ref={dialog} className="context-dialog" onCancel={close}>
        <div className="section-title">
          <h2>{tr("Kontext für Lumen")}</h2>
          <button
            type="button"
            aria-label={tr("Kontext schließen")}
            onClick={close}
          >
            <X />
          </button>
        </div>
        <p>
          {tr(
            "Nur die ausgewählten Quellen werden hinzugefügt. Große Dokumente liest Lumen abschnittsweise.",
          )}
        </p>
        <p className="muted">
          {tr("Notizen zuerst in Lumen Notes für Lumen freigeben.")}
        </p>
        {value.map((item, i) => (
          <div className="list-row" key={i}>
            <span>
              {item.title} ·{" "}
              {item.mode === "copy" ? tr("Kopie") : tr("Verknüpfung")} · Version{" "}
              {item.revision}
            </span>
            <button
              type="button"
              aria-label={tr("Entfernen: ") + item.title}
              onClick={() => change(value.filter((_, index) => index !== i))}
            >
              <X size={16} />
            </button>
          </div>
        ))}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <label>
          {tr("Notiz, Dokument oder Gesprächsbeitrag")}
          <select
            disabled={busy}
            value={selected ? selected.kind+":"+selected.id : ""}
            onChange={async (e) => {
              const row = rows.find((r) => r.kind+":"+r.id === e.target.value);
              setSelected(null);
              if (!row) return;
              request.current?.abort();
              const controller = new AbortController(); request.current = controller;
              setBusy(true);
              setError("");
              try {
                const preview = await api<Attachment & {text: string; truncated?: boolean}>("/context/preview", {id:row.id, kind:row.kind, revision:row.revision, mode}, undefined, controller.signal);
                if (!controller.signal.aborted) { setSelected(preview); if (preview.truncated) setMode("reference"); }
              } catch (e) {
                if (!controller.signal.aborted) setError((e as Error).message);
              } finally {
                if (!controller.signal.aborted) setBusy(false);
              }
            }}
          >
            <option value="">{tr("Auswählen …")}</option>
            {rows.map((row) => (
              <option key={row.kind+":"+row.id} value={row.kind+":"+row.id} disabled={!row.supported && !row.inspectable}>
                {row.kind === "file" ? "Lumen Drive" : row.kind === "conversation" ? tr("Gesprächsbeitrag") : "Lumen Notes"} · {row.title}{row.reason && !row.inspectable ? " · "+tr(row.reason) : ""}
              </option>
            ))}
          </select>
        </label>
        {next !== null && <button type="button" disabled={busy} onClick={() => void load(next)}>{tr("Weitere Inhalte")}</button>}
        {selected && (
          <>
            <pre className="context-excerpt">{selected.text}</pre>
            {selected.truncated && <p className="muted">{tr("Die Vorschau zeigt den ersten Abschnitt. Weitere Abschnitte bleiben für Lumen über den Verweis erreichbar.")}</p>}
            <fieldset>
              <legend>{tr("So verwenden")}</legend>
              <label>
                <input
                  type="radio"
                  name="context-mode"
                  checked={mode === "reference"}
                  onChange={() => setMode("reference")}
                />
                {tr(
                  "Verknüpfung: nur solange diese Version verfügbar und freigegeben ist",
                )}
              </label>
              <label>
                <input
                  type="radio"
                  name="context-mode"
                  checked={mode === "copy"}
                  disabled={selected.truncated && !completeCopies}
                  onChange={() => setMode("copy")}
                />
                {tr(
                  "Textkopie: den gelesenen Inhalt im Auftrag speichern; Änderungen oder Löschen der Quelle entfernen die Textkopie nicht",
                )}
              </label>
            </fieldset>
            <button
              type="button"
              className="primary"
              disabled={(maxItems !== null && value.length >= maxItems) || (mode === "copy" && selected.truncated && !completeCopies)}
              onClick={() => {
                change([
                  ...value.filter((v) => v.id !== selected.id || v.kind !== selected.kind),
                  {
                    id: selected.id,
                    kind: selected.kind,
                    revision: selected.revision,
                    title: selected.title,
                    mode,
                  },
                ]);
                close();
              }}
            >
              {tr("Diesen Kontext hinzufügen")}
            </button>
          </>
        )}
      </dialog>
    </>
  );
}
