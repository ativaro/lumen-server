// The server's images may come without OpenCode: Lumen then fetches it itself. Where the person waits for it, one
// sentence says how far that is or why it has not worked yet, and everything goes on by itself.
import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

export type EngineProgram = { percent?: number; cause?: "network" | "github" | "space" | "folder" | "file"; version?: string };

const causes = {
  network: "Lumen erreicht GitHub nicht und kann OpenCode deshalb noch nicht herunterladen. Prüfe, ob der Server ins Internet kommt und weder github.com noch githubusercontent.com gesperrt ist; Lumen versucht es weiter.",
  github: "OpenCode ließ sich nicht von GitHub herunterladen. Lumen versucht es weiter.",
  space: "Für OpenCode ist zu wenig Speicherplatz frei. Gib auf dem Server mindestens 500 MB frei; Lumen versucht es weiter.",
  folder: "Lumen kann OpenCode nicht in seinem Datenordner ablegen und starten. Die Serververwaltung muss prüfen, ob Lumen dort schreiben und Programme ausführen darf; Lumen versucht es weiter.",
  file: "Die von Hand abgelegte Datei passt nicht zu OpenCode {0}. Lege diese Fassung ab; Lumen versucht es weiter.",
};

export function engineSentence(engine: EngineProgram) {
  return engine.cause ? tr(causes[engine.cause]).replace("{0}", engine.version ?? "")
    : tr("Lumen lädt gerade das Programm OpenCode herunter ({0} %). Danach geht es von selbst weiter.").replace("{0}", String(engine.percent ?? 0));
}

/** Resolves once the server has the program; `say` hears the sentence meanwhile and "" at the end. */
export async function engineReady(say: (sentence: string) => void = () => {}, signal?: AbortSignal) {
  let waiting = false;
  try {
    for (;;) {
      const answer = await api<{ engine?: EngineProgram }>("/health", undefined, undefined, signal).catch(() => undefined);
      signal?.throwIfAborted();
      // No answer holds nothing back before a wait: the request that follows says itself what is wrong. Within one it
      // is a missed answer, and the wait goes on.
      if (answer ? !answer.engine : !waiting) return;
      if (answer?.engine) { waiting = true; say(engineSentence(answer.engine)); }
      await new Promise(resolve => setTimeout(resolve, 2000));
      signal?.throwIfAborted();
    }
  } finally {
    say("");
  }
}

/** The sentence while `active` and the program is still missing, else "". */
export function useEngine(active: boolean) {
  const [sentence, setSentence] = useState("");
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    engineReady(setSentence, controller.signal).catch(() => {});
    return () => { controller.abort(); setSentence(""); };
  }, [active]);
  return sentence;
}
