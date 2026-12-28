import { desktopRequirements } from "./desktop-requirements";
import { Info } from "lucide-react";
import { tr } from "./i18n";

/** What the check of a model at an address of one's own learned about its server (`own_model.rs`). */
export type OwnModel = {
  window: number | null;
  needed: number;
  program: "ollama" | "lmstudio" | "llamacpp" | "vllm" | null;
  tools: boolean | "refused" | null;
};

/** A computer of hers that offers its model through Lumen Desktop, or that a saved connection names. */
export type Computer = { device: string; name: string; reachable: boolean };

/** `own_model.rs`: the address of a model on one of her computers. */
export const computerAddress = (address: string) => address.startsWith("desktop://");
const addressOf = (computer: Computer) => `desktop://${computer.device}`;
/** `own_model::AWAY`, which also stands under a computer that sleeps before anything was asked of it. */
export const AWAY = "Dein Rechner ist gerade nicht erreichbar. Ist er an, sieh in Lumen Desktop unter „Befehle auf diesem Rechner“ nach dem Haken für das KI-Modell.";
/** A computer of hers that is no longer paired, as a choice names it. */
const gone = () => tr("Dieser Rechner ist nicht mehr verbunden.");
/** `own_model::UNPAIRED`: the same with the next step, as the server says it. */
export const unpaired = () => tr("Dieser Rechner ist nicht mehr verbunden. Wähle unter „KI und Modelle“ neu.");
const named = (computer: Computer) => tr("Auf {0}, über Lumen Desktop").replace("{0}", () => computer.name);
/** A saved address as the page shows it: a computer by its name. */
export function shownAddress(address: string, computers: Computer[]) {
  if (!computerAddress(address)) return address;
  const found = computers.find((computer) => addressOf(computer) === address);
  return found ? named(found) : gone();
}

/** Where her own model runs: on one of her computers, or at an address she writes (`""`). Nothing without a computer.
 *  Under the choice: what stands in the way of the chosen computer (`error`), or what to do while it sleeps. */
export function ModelPlace({ computers, address, choose, error }: { computers: Computer[]; address: string; choose: (address: string) => void; error?: string }) {
  const here = computerAddress(address);
  if (!computers.length && !here) return null;
  const asleep = computers.some((computer) => addressOf(computer) === address && !computer.reachable);
  return (
    <div className="full">
      <label>
        {tr("Wo läuft das Modell?")}
        <select value={here ? address : ""} onChange={(e) => choose(e.target.value)}>
          {computers.map((computer) => (
            <option key={computer.device} value={addressOf(computer)}>
              {named(computer)}{!computer.reachable && ` · ${tr("gerade nicht erreichbar")}`}
            </option>
          ))}
          {here && !computers.some((computer) => addressOf(computer) === address) && <option value={address}>{gone()}</option>}
          <option value="">{tr("Unter einer Adresse")}</option>
        </select>
      </label>
      {/* There from the start, so that what appears in it is read out. */}
      <div className="local-address-state" aria-live="polite">{(error || asleep) && <p>{error || tr(AWAY)}</p>}</div>
    </div>
  );
}

/** Whether something stands in the way of this model. */
export const needsNotes = (own?: OwnModel) =>
  Boolean(own && ((own.window !== null && own.window < own.needed) || own.tools === false || own.tools === "refused"));

/** How each program is given a larger window. llama.cpp shares one window among four requests unless told otherwise. */
const larger = () => ({
  ollama: tr("Ollama: beim Start OLLAMA_CONTEXT_LENGTH=32768 setzen oder in der App die „Context length“ erhöhen."),
  lmstudio: tr("LM Studio: beim Laden des Modells die Kontextlänge auf 32768 stellen."),
  llamacpp: tr("llama.cpp: llama-server mit -np 1 -c 32768 starten."),
  vllm: tr("vLLM: mit --max-model-len 32768 starten."),
});

/** What stands in the way of this model, with the next step. Nothing where nothing does. `retest`: how to check the
 *  connection again, by the button of the form the notes stand in. */
export function OwnModelNotes({ own, retest }: { own?: OwnModel; retest: string }) {
  if (!own) return null;
  const note = (title: string, next: string) => (
    <div role="status" className="connection-note">
      <Info size={16} aria-hidden="true" />
      <div><strong>{title}</strong><p>{next}</p></div>
    </div>
  );
  return (
    <>
      {own.window !== null && own.window < own.needed && note(
        tr("Das Kontextfenster dieses Modells ist zu klein."),
        `${tr("Es liest auf einmal nur")} ${own.window} ${tr("Token (Wortstücke). Für Aufträge stell das Kontextfenster auf 32768.")} ${own.program ? larger()[own.program] : ""} ${retest}`,
      )}
      {own.tools === false && note(
        tr("Dieses Modell benutzt keine Werkzeuge."),
        tr("Fragen beantwortet es, Aufträge wahrscheinlich nicht. Wähle dafür ein Modell mit Werkzeugen."),
      )}
      {own.tools === "refused" && note(
        tr("Dieses Modell nimmt keine Werkzeuge an."),
        own.program === "vllm"
          ? tr("Damit scheitern auch Fragen an Lumen. Starte vLLM mit --enable-auto-tool-choice und --tool-call-parser.")
          : tr("Damit scheitern auch Fragen an Lumen. Wähle ein Modell mit Werkzeugen."),
      )}
    </>
  );
}

export function LocalGuide() {
  return (
    <details className="own-model-guide">
      <summary>{tr("So richtest du ein lokales Modell ein")}</summary>
      <p>{tr("Starte Ollama, LM Studio, llama.cpp oder vLLM auf dem Rechner mit dem Modell und mach das Programm im Heimnetz erreichbar:")}</p>
      <ul>
        <li>{tr("Ollama (Port 11434): in der App „Expose Ollama to the network“ einschalten oder OLLAMA_HOST=0.0.0.0 setzen.")}</li>
        <li>{tr("LM Studio (Port 1234): „Serve on Local Network“ einschalten.")}</li>
        <li>{tr("llama.cpp (Port 9931, ältere Versionen 8080): mit --host 0.0.0.0 starten.")}</li>
        <li>{tr("vLLM (Port 8000): ist von sich aus im Netz erreichbar.")}</li>
      </ul>
      <p>{tr("Stell sein Kontextfenster, also wie viel Text das Modell auf einmal liest, auf 32768 Token oder mehr.")}</p>
      <p>{tr("Ein so geöffnetes Programm kann jeder in deinem Heimnetz benutzen, auch ohne Lumen.")}</p>
      <p>{desktopRequirements()}{" "}{tr("Ohne Freigabe im Netz geht es mit Lumen Desktop: Öffne dort „Befehle auf diesem Rechner“ und setz den Haken „Lumen darf das KI-Modell dieses Rechners benutzen“. Dann kannst du den Rechner hier auswählen; bis er erscheint, kann es eine Minute dauern. Fehlt der Haken, aktualisiere Lumen Desktop.")}</p>
    </details>
  );
}
