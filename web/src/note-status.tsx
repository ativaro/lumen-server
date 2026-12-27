// What a note's editor says about saving, the same in Notes and beside a chat.
import { tr } from "./i18n";
import type { SaveState } from "./note-save";

/** `typed`: a memory entry that waits for its button. `untitled`: a note whose title she emptied. */
export function SaveStatus({state, error, revision}: {state: SaveState | "typed" | "untitled"; error: string; revision?: number}) {
  return <span role="status" className={state === "offline" || state === "refused" || state === "ended" || state === "untitled" ? "note-unsaved" : undefined}>
    {state === "saved" ? revision === undefined ? tr("Gespeichert") : tr("Gespeichert · Version ") + revision
      : state === "typed" ? tr("Ungespeicherte Änderungen")
      : state === "pending" ? tr("Speichert …")
      : state === "untitled" ? tr("Nicht gespeichert: Gib der Notiz einen Titel.")
      : state === "offline" ? error ? tr("Nicht gespeichert. {0} Lumen versucht es weiter.").replace("{0}", () => tr(error))
        : tr("Nicht gespeichert: keine Verbindung. Lumen versucht es weiter.")
      : state === "ended" ? tr("Nicht gespeichert: Du kannst hier nicht mehr schreiben.")
      : tr("Nicht gespeichert:") + " " + tr(error)}
  </span>;
}

/** Her own text that did not reach the note, to take over by hand. */
export function UnsavedText({text, action, discard}: {text: string; action: (fn: () => Promise<unknown>) => unknown; discard: () => void}) {
  return <section className="knowledge-kept" aria-label={tr("Dein nicht gespeicherter Text")}>
    <div className="inline-actions">
      <strong>{tr("Dein nicht gespeicherter Text")}</strong>
      <button type="button" className="secondary" onClick={() => void action(() => navigator.clipboard.writeText(text))}>{tr("Kopieren")}</button>
      <button type="button" className="text-button" onClick={discard}>{tr("Verwerfen")}</button>
    </div>
    <textarea readOnly aria-label={tr("Dein nicht gespeicherter Text")} value={text}/>
  </section>;
}
