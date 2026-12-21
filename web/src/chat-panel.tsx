// Lumen beside a chat (a sheet on the phone): the person's own conversation about it. Its buttons are sentences of that
// conversation; nothing here is a kind of run.
import { useEffect, useRef, useState, type FormEvent } from "react";
import { SendHorizontal, X } from "lucide-react";
import { read, write } from "./chat-outbox";
import { active, LumenRun, type Marked, type Run } from "./chat-lumen";
import { tr } from "./i18n";

export function LumenPanel({ me, chat, context, drop, runs, say, happened, follow, take, unmark, close, changed, failed }: {
  /** Whose question this is and in which chat: what she has typed stays until she asks, also over a restart. */
  me: string; chat: string;
  /** What the next question is about; `drop` takes a message out of it again. */
  context: string; drop?: () => void; runs: Run[];
  say: (words: string) => Promise<boolean>; happened: () => void;
  /** The sentence that follows what she looked at last. */
  follow?: { label: string; go: () => void };
  take?: (words: string) => void; unmark: (marked: Marked[]) => void; close: () => void; changed: () => void; failed: (error: unknown) => void;
}) {
  const [words, setWords] = useState(() => read<string>("panel", me, chat) ?? "");
  useEffect(() => { write("panel", me, chat, words); }, [me, chat, words]);
  const thread = useRef<HTMLDivElement>(null);
  const busy = runs.some(active);
  useEffect(() => { if (thread.current) thread.current.scrollTop = thread.current.scrollHeight; }, [runs.length]);
  async function submit(event: FormEvent) {
    event.preventDefault();
    const asked = words.trim();
    if (busy || !asked) return;
    setWords("");
    if (!await say(asked)) setWords(old => old || asked);
  }
  return <aside className="ch-side" id="ch-side" aria-label="Lumen">
    <div className="ch-sidehead">
      <span className="ch-talkname"><b>Lumen</b><small>{tr("Nur du siehst dieses Gespräch.")}</small></span>
      <button className="ch-close" aria-label={tr("Nebenansicht schließen")} onClick={close}><X size={18} aria-hidden="true" /></button>
    </div>
    <div className="ch-sidebody" ref={thread} aria-live="polite">
      {!runs.length && <p className="ch-empty">{tr("Frag mich etwas. Nach außen geht nichts ohne dein Erlauben.")}</p>}
      {runs.map(run => <LumenRun key={run.key} run={run} turn newest={run === runs.at(-1)} take={take} unmark={unmark} changed={changed} failed={failed} />)}
    </div>
    <form className="ch-talk" onSubmit={submit}>
      <p className="ch-context">{context}{drop && <button type="button" className="ch-quiet" aria-label={tr("Bezug zur Nachricht entfernen")} onClick={drop}><X size={14} aria-hidden="true" /></button>}</p>
      <div className="ch-sentences">
        <button type="button" disabled={busy} onClick={() => void say(tr("Was braucht mich?"))}>{tr("Was braucht mich?")}</button>
        <button type="button" disabled={busy} onClick={happened}>{tr("Was ist passiert?")}</button>
        {follow && <button type="button" disabled={busy} onClick={follow.go}>{follow.label}</button>}
      </div>
      <div className="ch-talkline">
        <input value={words} maxLength={8000} placeholder={tr("Schreib Lumen …")} aria-label={tr("Nachricht an Lumen")} autoComplete="off" onChange={event => setWords(event.target.value)} />
        <button className="ch-round" disabled={busy || !words.trim()} aria-label={tr("An Lumen senden")}><SendHorizontal size={18} aria-hidden="true" /></button>
      </div>
    </form>
  </aside>;
}
