import { tr } from "./i18n";
import { useRef, useState } from "react";
import { Paperclip, X } from "lucide-react";
import { api } from "./api";
export type Attachment = {
  id: string;
  kind: "note" | "file";
  revision: number;
  mode: "reference" | "copy";
  title: string;
};
export function ContextPicker({
  workspace,
  value,
  change,
}: {
  workspace: string;
  value: Attachment[];
  change: (value: Attachment[]) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [rows, setRows] = useState<Attachment[]>([]),
    [selected, setSelected] = useState<(Attachment & { text: string }) | null>(
      null,
    ),
    [mode, setMode] = useState<"reference" | "copy">("reference"),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  async function open() {
    dialog.current?.showModal();
    setError("");
    setSelected(null);
    setBusy(true);
    try {
      const [notes, files] = await Promise.all([
        api("/documents?workspace=" + workspace + "&ai_only=true"),
        api("/files?workspace=" + workspace),
      ]);
      setRows([
        ...notes.map((n: any) => ({
          id: n.id,
          kind: "note",
          title: n.title,
          revision: n.revision,
        })),
        ...files.map((f: any) => ({
          id: f.id,
          kind: "file",
          title: f.name,
          revision: f.version,
        })),
      ]);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button
        type="button"
        className="composer-tool"
        aria-label={tr("Kontext anhängen")}
        onClick={open}
      >
        <Paperclip size={20} />
        {value.length > 0 && <small>{value.length}</small>}
      </button>
      <dialog ref={dialog} className="context-dialog">
        <div className="section-title">
          <h2>{tr("Kontext für Lumen")}</h2>
          <button
            type="button"
            aria-label={tr("Kontext schließen")}
            onClick={() => dialog.current?.close()}
          >
            <X />
          </button>
        </div>
        <p>
          {tr(
            "Nur die ausgewählten Inhalte werden diesem Auftrag hinzugefügt. Texte bis insgesamt 60.000 Zeichen.",
          )}
        </p>
        <p className="muted">
          {tr("Notizen zuerst in Lumen Wissen für Lumen freigeben.")}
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
          {tr("Notiz oder Textdatei")}
          <select
            disabled={busy}
            value={selected?.id || ""}
            onChange={async (e) => {
              const row = rows.find((r) => r.id === e.target.value);
              setSelected(null);
              if (!row) return;
              setBusy(true);
              setError("");
              try {
                setSelected(
                  await api("/context/preview?workspace=" + workspace, {
                    ...row,
                    mode,
                  }),
                );
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            <option value="">{tr("Auswählen …")}</option>
            {rows.map((row) => (
              <option key={row.id} value={row.id}>
                {row.kind === "file" ? "Drive" : tr("Wissen")} · {row.title}
              </option>
            ))}
          </select>
        </label>
        {selected && (
          <>
            <pre className="context-excerpt">{selected.text}</pre>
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
                  onChange={() => setMode("copy")}
                />
                {tr(
                  "Kopie: diese Fassung im Auftrag speichern; Änderungen oder Löschen der Quelle entfernen die Kopie nicht",
                )}
              </label>
            </fieldset>
            <button
              type="button"
              className="primary"
              disabled={value.length >= 20}
              onClick={() => {
                change([
                  ...value.filter((v) => v.id !== selected.id),
                  {
                    id: selected.id,
                    kind: selected.kind,
                    revision: selected.revision,
                    title: selected.title,
                    mode,
                  },
                ]);
                dialog.current?.close();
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
