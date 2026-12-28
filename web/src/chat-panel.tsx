// Lumen beside a chat (a sheet on the phone): the person's own conversation about it. Its buttons are sentences of that
// conversation; nothing here is a kind of run.
import { useEffect, useRef, useState, type FormEvent } from "react";
import { SendHorizontal, X } from "lucide-react";
import { read, write } from "./chat-outbox";
import { Asked, active, awaitsHer, LumenRun, type Marked, type Run } from "./chat-lumen";
import { ContextPicker, type Attachment } from "./context-picker";
import { isDesktopPresentation } from "./app-routes";
import { tr } from "./i18n";

/** A question of hers the server does not have: refused, or waiting for a connection. */
export type Unasked = { key: string; words: string; /** What goes with it. */ names: string[]; said: string; failed: boolean; again?: () => void; drop: () => void;
  /** What „Ändern“ puts into the field again. */ change?: { words: string; to?: { task: string; job?: string | null }; about?: number; things: Attachment[] } };

export function LumenPanel({ me, chat, context, minutes, refused, runs, unasked, say, happened, follow, take, unmark, close, changed, failed }: {
  /** Whose question this is and in which chat: what she has typed stays until she asks, also over a restart. */
  me: string; chat: string;
  /** What the next question is about, unless what she has typed is about a message. */
  context: string; minutes: (seq: number) => boolean; runs: Run[]; unasked: Unasked[];
  /** Why the server did not take the last question. */
  refused: string;
  /** `to`: the job she answers with these words. `about`: the message they are about, 0 for nothing of this chat.
   *  `things`: what she attached to them. `back` puts a refused question into the field again, if nothing new stands there. */
  say: (words: string, to?: { task: string; job?: string | null }, about?: number, things?: Attachment[], back?: () => boolean) => void; happened: () => void;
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
  // What she attached, kept as her words are: references to things in her Drive, Notes and conversations, never a file.
  const [things, setThings] = useState(() => read<Attachment[]>("panel-with", me, chat) ?? []);
  useEffect(() => { write("panel-with", me, chat, things.length ? things : null); }, [me, chat, things]);
  // The chat window of her desktop opens no file and no note, so it attaches none.
  const attaches = !isDesktopPresentation();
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
  }, [runs.length, unasked.length]);
  useEffect(() => {
    // Only the first of them, and at the end it stands where the column already is.
    if (!waits || (led.current ??= waits) !== waits || first === runs.length - 1) return;
    const box = thread.current!;
    // Only the column scrolls, never the page behind the sheet of a phone.
    box.scrollTop += box.children[first].getBoundingClientRect().top - box.getBoundingClientRect().top;
  }, [waits]);
  // What is attached by the time a refusal arrives.
  const attached = useRef(things);
  attached.current = things;
  function put(asked: string, about?: number, to?: { task: string; job?: string | null }, had: Attachment[] = []) {
    setWords(asked); setAbout(about); setAnswered(to); setThings(had);
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    const asked = words.trim(), was = about, to = answered, had = attaches ? things : [];
    if (busy || !asked) return;
    // What the words are about leaves with them at once: the column may be shut before the server has answered.
    put("");
    // Refused, all of it comes back together, into an empty field with nothing attached; else the question stays above.
    say(asked, to, was, had, () => {
      if (!input.current || input.current.value || attached.current.length) return false;
      put(asked, was, to, had);
      return true;
    });
  }
  return <aside className="ch-side" id="ch-side" aria-label="Lumen" data-drop>
    <div className="ch-sidehead">
      <span className="ch-talkname"><b>Lumen</b><small>{tr("Nur du siehst dieses Gespräch.")}</small></span>
      <button className="ch-close" aria-label={tr("Nebenansicht schließen")} onClick={close}><X size={18} aria-hidden="true" /></button>
    </div>
    <div className="ch-sidebody" ref={thread} aria-live="polite">
      {!runs.length && !unasked.length && <p className="ch-empty">{tr("Frag mich etwas. Nach außen geht nichts ohne dein Erlauben.")}</p>}
      {runs.map(run => <LumenRun chat={chat} key={run.key} run={run} turn newest={run === runs.at(-1)} again={ends.includes(run)} take={take} unmark={unmark} changed={changed} failed={failed}
        answer={run.aside && !run.followed && !active(run) ? () => { setAnswered({ task: run.task, job: run.job }); input.current?.focus(); } : undefined} />)}
      {unasked.map(({ change, ...row }) => <article key={row.key} className="ch-turn">
        <Asked words={row.words} names={row.names} />
        <p role={row.failed ? "alert" : "status"}>{row.said}</p>
        <div className="ch-lumenacts">
          {row.again && <button type="button" className="secondary" onClick={row.again}>{tr("Erneut versuchen")}</button>}
          {change && !words && !things.length && <button type="button" className="ch-quiet" onClick={() => { put(change.words, change.about, change.to, change.things); row.drop(); input.current?.focus(); }}>{tr("Ändern")}</button>}
          <button type="button" className="ch-quiet" onClick={row.drop}>{tr("Verwerfen")}</button>
        </div>
      </article>)}
    </div>
    <form className="ch-talk" onSubmit={submit}>
      <p className="ch-context">{answered ? tr("Antwort auf „{0}“").replace("{0}", answered.job ?? "Lumen")
        : about ? minutes(about) ? tr("Zum Protokoll · Nachricht {0}").replace("{0}", String(about)) : tr("Zu dieser Nachricht") + " · " + about
        : about === 0 ? tr("Ohne Bezug zu diesem Chat") : context}
        {answered ? <button type="button" className="ch-quiet" aria-label={tr("Antwort abbrechen")} onClick={() => setAnswered(undefined)}><X size={14} aria-hidden="true" /></button>
          : about !== undefined && <button type="button" className="ch-quiet" aria-label={about ? tr("Bezug zur Nachricht entfernen") : tr("Wieder zu diesem Chat fragen")} onClick={() => setAbout(undefined)}><X size={14} aria-hidden="true" /></button>}</p>
      <div className="ch-sentences">
        <button type="button" disabled={busy} onClick={() => void say(tr("Was braucht mich?"))}>{tr("Was braucht mich?")}</button>
        <button type="button" disabled={busy} onClick={happened}>{tr("Was ist passiert?")}</button>
        {follow && <button type="button" disabled={busy} onClick={follow.go}>{follow.label}</button>}
      </div>
      {refused && <p className="error" role="alert">{refused}</p>}
      <div className="ch-talkline">
        {attaches && <ContextPicker value={things} change={setThings} />}
        <textarea ref={input} rows={1} value={words} placeholder={tr("Schreib Lumen …")} aria-label={tr("Nachricht an Lumen")} autoComplete="off" onChange={event => { setWords(event.target.value); if (!event.target.value && about === 0) setAbout(undefined); }}
          // As in the chat's input: Enter sends, Shift+Enter and Enter on a touch screen break the line.
          onKeyDown={event => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && !matchMedia("(pointer: coarse)").matches) { event.preventDefault(); event.currentTarget.form!.requestSubmit(); } }} />
        <button className="ch-round" disabled={busy || !words.trim()} aria-label={tr("An Lumen senden")}><SendHorizontal size={18} aria-hidden="true" /></button>
      </div>
    </form>
  </aside>;
}
