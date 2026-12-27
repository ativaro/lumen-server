// Lumen beside a chat (a sheet on the phone): the person's own conversation about it. Its buttons are sentences of that
// conversation; nothing here is a kind of run.
import { useEffect, useRef, useState, type FormEvent } from "react";
import { SendHorizontal, X } from "lucide-react";
import { read, write } from "./chat-outbox";
import { active, awaitsHer, LumenRun, type Marked, type Run } from "./chat-lumen";
import { tr } from "./i18n";

export function LumenPanel({ me, chat, context, refused, runs, say, happened, follow, take, unmark, close, changed, failed }: {
  /** Whose question this is and in which chat: what she has typed stays until she asks, also over a restart. */
  me: string; chat: string;
  /** What the next question is about, unless what she has typed is about a message. */
  context: string; runs: Run[];
  /** Why the server did not take the last question. */
  refused: string;
  /** `after`: the job she answers with these words. `about`: the message they are about, 0 for nothing of this chat. */
  say: (words: string, after?: string, about?: number) => Promise<boolean>; happened: () => void;
  /** The sentence that follows what she looked at last. */
  follow?: { label: string; go: () => void };
  take?: (words: string) => void; unmark: (marked: Marked[]) => void; close: () => void; changed: () => void; failed: (error: unknown) => void;
}) {
  const [words, setWords] = useState(() => read<string>("panel", me, chat) ?? "");
  useEffect(() => { write("panel", me, chat, words); }, [me, chat, words]);
  // The number of the message those words are about („Auftrag vorbereiten“), or 0 where they are about nothing of this
  // chat („Ruhe“): kept with them, and sent with them only. Without words kept there is nothing they are about: an emptied
  // draft takes it along.
  const [about, setAbout] = useState(() => read<string>("panel", me, chat)?.trim() ? read<number>("panel-about", me, chat) ?? undefined : undefined);
  useEffect(() => { write("panel-about", me, chat, about ?? null); }, [me, chat, about]);
  // The job those words answer („Antworten“): kept with them in the same way. Also one that is followed or no longer
  // listed: the server goes on at the end of its conversation, or refuses where it cannot.
  const [answered, setAnswered] = useState(() => read<string>("panel", me, chat)?.trim() ? read<{ task: string; job?: string | null }>("panel-answer", me, chat) ?? undefined : undefined);
  useEffect(() => { write("panel-answer", me, chat, answered ?? null); }, [me, chat, answered]);
  const thread = useRef<HTMLDivElement>(null);
  // A job standing here neither holds the input nor is gone on from, unless she answers it. Nor does a card that waits
  // for her: only what still works does.
  const busy = runs.some(run => !run.aside && active(run) && !awaitsHer(run));
  // „Erneut versuchen“ stands at her last turn and at the last job: what arrived of the other since takes it from neither.
  const ends = [false, true].map(aside => runs.filter(run => !!run.aside === aside).at(-1));
  const input = useRef<HTMLTextAreaElement>(null);
  // The column follows its end. What waits for her may stand far above: there the column opens, also when only a later
  // read brings it, and newer runs do not take her from it while she has it in sight.
  const first = runs.findIndex(awaitsHer), waits = runs[first]?.task, led = useRef<string>(undefined);
  useEffect(() => {
    const box = thread.current!, view = box.getBoundingClientRect(), card = led.current ? box.children[first]?.getBoundingClientRect() : undefined;
    // Her own question, which the server does not list yet, always shows.
    if (card && runs.at(-1)?.task && card.bottom > view.top && card.top < view.bottom) return;
    box.scrollTop = box.scrollHeight;
  }, [runs.length]);
  useEffect(() => {
    // Only the first of them, and at the end it stands where the column already is.
    if (!waits || (led.current ??= waits) !== waits || first === runs.length - 1) return;
    const box = thread.current!;
    // Only the column scrolls, never the page behind the sheet of a phone.
    box.scrollTop += box.children[first].getBoundingClientRect().top - box.getBoundingClientRect().top;
  }, [waits]);
  async function submit(event: FormEvent) {
    event.preventDefault();
    const asked = words.trim(), was = about, to = answered;
    if (busy || !asked) return;
    // What the words are about leaves with them at once: the column may be shut before the server has answered.
    setWords(""); setAbout(undefined); setAnswered(undefined);
    // Refused, the words come back with what they are about, unless she writes something new by now.
    if (!await say(asked, to?.task, was) && !input.current?.value) { setWords(asked); setAbout(was); setAnswered(to); }
  }
  return <aside className="ch-side" id="ch-side" aria-label="Lumen">
    <div className="ch-sidehead">
      <span className="ch-talkname"><b>Lumen</b><small>{tr("Nur du siehst dieses Gespräch.")}</small></span>
      <button className="ch-close" aria-label={tr("Nebenansicht schließen")} onClick={close}><X size={18} aria-hidden="true" /></button>
    </div>
    <div className="ch-sidebody" ref={thread} aria-live="polite">
      {!runs.length && <p className="ch-empty">{tr("Frag mich etwas. Nach außen geht nichts ohne dein Erlauben.")}</p>}
      {runs.map(run => <LumenRun key={run.key} run={run} turn newest={run === runs.at(-1)} again={ends.includes(run)} take={take} unmark={unmark} changed={changed} failed={failed}
        answer={run.aside && !run.followed && !active(run) ? () => { setAnswered({ task: run.task, job: run.job }); input.current?.focus(); } : undefined} />)}
    </div>
    <form className="ch-talk" onSubmit={submit}>
      <p className="ch-context">{answered ? tr("Antwort auf „{0}“").replace("{0}", answered.job ?? "Lumen") : about ? tr("Zu dieser Nachricht") : about === 0 ? tr("Ohne Bezug zu diesem Chat") : context}
        {answered ? <button type="button" className="ch-quiet" aria-label={tr("Antwort abbrechen")} onClick={() => setAnswered(undefined)}><X size={14} aria-hidden="true" /></button>
          : about !== undefined && <button type="button" className="ch-quiet" aria-label={about ? tr("Bezug zur Nachricht entfernen") : tr("Wieder zu diesem Chat fragen")} onClick={() => setAbout(undefined)}><X size={14} aria-hidden="true" /></button>}</p>
      <div className="ch-sentences">
        <button type="button" disabled={busy} onClick={() => void say(tr("Was braucht mich?"))}>{tr("Was braucht mich?")}</button>
        <button type="button" disabled={busy} onClick={happened}>{tr("Was ist passiert?")}</button>
        {follow && <button type="button" disabled={busy} onClick={follow.go}>{follow.label}</button>}
      </div>
      {refused && <p className="error" role="alert">{refused}</p>}
      <div className="ch-talkline">
        <textarea ref={input} rows={1} value={words} placeholder={tr("Schreib Lumen …")} aria-label={tr("Nachricht an Lumen")} autoComplete="off" onChange={event => { setWords(event.target.value); if (!event.target.value && about === 0) setAbout(undefined); }}
          // As in the chat's input: Enter sends, Shift+Enter and Enter on a touch screen break the line.
          onKeyDown={event => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && !matchMedia("(pointer: coarse)").matches) { event.preventDefault(); event.currentTarget.form!.requestSubmit(); } }} />
        <button className="ch-round" disabled={busy || !words.trim()} aria-label={tr("An Lumen senden")}><SendHorizontal size={18} aria-hidden="true" /></button>
      </div>
    </form>
  </aside>;
}
