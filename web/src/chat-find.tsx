// The search of one chat as a bar under its head: the word, how many hits, and the way through them in the chat itself
// (Enter and ↑ to the previous hit, an older message above; Shift+Enter and ↓ to the next one, a newer message below).
// It asks what the search over all apps asks (`/search?chat=`, search.tsx), so what may be found is decided by the server;
// the page gets the numbers of the messages and shows the one the bar stands on (`show`). Where the words stand in a file
// or another thing of that message, a line under the bar says in which and shows the passage.
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { ChevronDown, ChevronUp, X } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { Passage, type Inside } from "./search";

type Page = { groups: { hits: { seq: number; found?: Inside }[]; next: number | null }[] };
type Found = { word: string; seqs: string[]; inside: Record<string, Inside>; next: number | null };
const say = (text: string, ...values: string[]) => tr(text).replace(/\{(\d)\}/g, (_, at) => values[Number(at)] ?? "");

/** One page of hits of a chat, newest first: their numbers, and where the next (older) page goes on. */
async function ask(chat: string, word: string, before?: number, signal?: AbortSignal) {
  const query = new URLSearchParams({ q: word, chat, ...before === undefined ? {} : { app: "chat", before: String(before) } });
  const group = (await api<Page>("/search?" + query, undefined, undefined, signal)).groups[0];
  const hits = group?.hits ?? [];
  return { seqs: hits.map(hit => String(hit.seq)), inside: Object.fromEntries(hits.flatMap(hit => hit.found ? [[String(hit.seq), hit.found]] : [])) as Record<string, Inside>, next: group?.next ?? null };
}

/** `show` gets the number of the message to stand on ("" for none); the bar keeps it highlighted until it is closed. */
export function ChatFind({ chat, show, close }: { chat: string; show: (seq: string) => void; close: () => void }) {
  const field = useRef<HTMLInputElement>(null), latest = useRef({ show, found: undefined as Found | undefined }), loading = useRef(false);
  const [q, setQ] = useState(""), [found, setFound] = useState<Found>(), [at, setAt] = useState(0), [failed, setFailed] = useState(false), [again, setAgain] = useState(0);
  latest.current = { show, found };
  const word = q.trim().length < 2 ? "" : q.trim().slice(0, 200);

  useEffect(() => field.current?.focus(), []);
  // The hits shown stay until the next ones are here; a short rest, so that not every letter asks. The newest hit (the first of the
  // list) is the one to stand on first.
  useEffect(() => {
    setFailed(false);
    if (!word) { setFound(undefined); latest.current.show(""); return; }
    const controller = new AbortController();
    const timer = setTimeout(() => ask(chat, word, undefined, controller.signal).then(
      page => { if (controller.signal.aborted) return; setFound({ word, ...page }); setAt(0); latest.current.show(page.seqs[0] ?? ""); },
      () => { if (!controller.signal.aborted) { setFound(undefined); setFailed(true); latest.current.show(""); } },
    ), 120);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [chat, word, again]);

  /** The hits are in the order the server gives them, newest first, so an older message is the following one of the list. `older` goes
   *  up in the chat (Enter, ↑), the other way down (Shift+Enter, ↓). Past the last hit of the page the next page is asked for; only past
   *  the very end it begins anew. */
  async function move(older: boolean) {
    if (!found?.seqs.length || loading.current) return;
    let { seqs, inside, next } = found;
    if (older && at === seqs.length - 1 && next !== null) {
      loading.current = true;
      try {
        const more = await ask(chat, found.word, next);
        if (latest.current.found !== found) return;
        seqs = [...seqs, ...more.seqs.filter(seq => !seqs.includes(seq))]; inside = { ...inside, ...more.inside }; next = more.next;
        setFound({ word: found.word, seqs, inside, next });
      } catch { setFailed(true); return; } finally { loading.current = false; }
    }
    const to = (at + (older ? 1 : -1) + seqs.length) % seqs.length;
    setAt(to); show(seqs[to]);
  }
  function keys(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Escape") { event.preventDefault(); close(); return; }
    // On a button Enter presses it; only in the word it goes through the hits.
    if (event.target !== field.current) return;
    if (event.key === "ArrowDown" || event.key === "Enter" && event.shiftKey) { event.preventDefault(); void move(false); }
    else if (event.key === "ArrowUp" || event.key === "Enter") { event.preventDefault(); void move(true); }
  }

  const count = found?.seqs.length ?? 0;
  const here = found && found.word === word ? found.inside[found.seqs[at]] : undefined;
  return <div className="ch-find" id="ch-find" role="search" aria-label={tr("In diesem Chat suchen")} onKeyDown={keys}>
    <input ref={field} type="text" inputMode="search" enterKeyHint="next" autoComplete="off" maxLength={200} value={q}
      placeholder={tr("In diesem Chat suchen")} aria-label={tr("In diesem Chat suchen")} onChange={event => setQ(event.target.value)} />
    {failed ? <small className="ch-find-state" role="alert">{tr("Die Suche hat nicht geklappt.")} <button type="button" className="ch-quiet" onClick={() => { setAgain(again + 1); field.current?.focus(); }}>{tr("Erneut versuchen")}</button></small>
      : word && <small className="ch-find-state" role="status">
        {!found || found.word !== word ? tr("Wird gesucht …") : !count ? tr("Nichts gefunden.") : say(found.next !== null ? "mehr als {0} Treffer" : "{0} Treffer", String(count))}
        {count > 0 && <span className="sr-only">{", " + say("Nummer {0}", String(at + 1))}</span>}
      </small>}
    <button type="button" className="secondary ch-panel" aria-label={tr("Vorheriger Treffer")} title={tr("Vorheriger Treffer")} disabled={!count} onClick={() => void move(true)}><ChevronUp size={18} aria-hidden="true" /></button>
    <button type="button" className="secondary ch-panel" aria-label={tr("Nächster Treffer")} title={tr("Nächster Treffer")} disabled={!count} onClick={() => void move(false)}><ChevronDown size={18} aria-hidden="true" /></button>
    <button type="button" className="secondary ch-panel" aria-label={tr("Suche schließen")} title={tr("Suche schließen")} onClick={close}><X size={18} aria-hidden="true" /></button>
    {here && <p className="ch-find-found"><Passage found={here} words={word.split(/\s+/)} /></p>}
  </div>;
}
