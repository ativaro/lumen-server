// A note saves itself. An entry exists only while something of it is not saved yet; it lives outside the page's
// views, so another note or another app can be opened meanwhile. One request per note is under way at a time, each
// names the text she typed on (the server merges, `note_merge`), and one that got no answer goes out again unchanged.

import { whyWaiting } from "./api";

export type Draft = {id: string; revision: number; title: string; body: string} & Record<string, any>;
/** `pending` is on its way, `offline` did not get through and tries again, `refused` and `ended` wait for her. */
export type SaveState = "saved" | "pending" | "offline" | "refused" | "ended";
export type Send = (base: Draft, sent: Draft, operation: string) => Promise<Draft>;
export type Held = {
  /** The state her draft was typed on, and her draft. */
  base: Draft; draft: Draft; send: Send; state: SaveState; error: string;
};
type Entry = Held & {
  unanswered: {base: Draft; sent: Draft; operation: string} | null;
  running: Promise<void> | null; timer: number; since: number; tries: number;
};

const FIELDS = ["title", "body", "collection", "ai_override", "confirmed"] as const;
/** Typing pauses this long before a save goes out; while she types on, one goes out this often at the latest. */
const PAUSE = 700, AT_LEAST = 5000;
const entries = new Map<string, Entry>();
type Watcher = (id: string, held: Held, answered: boolean) => void;
const watchers = new Set<Watcher>();

/** The server takes blank lines at the very end for nothing: that alone does not take the line she just opened. */
export const sameText = (a: string, b: string) => a.trimEnd() === b.trimEnd();
const changed = (entry: Entry) => FIELDS.some(field => entry.base[field] !== entry.draft[field]);
export const heldNote = (id: string): Held | undefined => entries.get(id);
/** Every change of an entry, also the last one: then `state` is `saved` and `draft` what the server holds.
 * `answered`: the server just answered. An editor must take the new draft before it takes another keystroke
 * (`flushSync`): `base` already counts it as seen, so an older text would take back what others added. */
export function watchNotes(watcher: Watcher) {
  watchers.add(watcher);
  return () => { watchers.delete(watcher); };
}
function tell(entry: Entry, answered = false) { for (const watcher of watchers) watcher(entry.draft.id, entry, answered); }

/** She typed: `draft` is what she has now, `base` the saved state it began from (kept while the entry lives). */
export function editNote(base: Draft, draft: Draft, send: Send) {
  let entry = entries.get(draft.id);
  if (!entry) {
    entry = {base, draft, send, state: "pending", error: "", unanswered: null, running: null, timer: 0, since: 0, tries: 0};
    entries.set(draft.id, entry);
  }
  entry.draft = draft; entry.send = send;
  if (entry.state === "ended") return tell(entry);
  // Typed back to what is saved: nothing to send.
  if (!changed(entry) && !entry.running && !entry.unanswered) return drop(entry.draft.id, entry.base);
  if (entry.state !== "offline") entry.state = "pending";
  schedule(entry);
  tell(entry);
}

function schedule(entry: Entry, wait?: number) {
  clearTimeout(entry.timer);
  entry.since ||= Date.now();
  entry.timer = window.setTimeout(() => void push(entry), wait ?? Math.max(0, Math.min(PAUSE, entry.since + AT_LEAST - Date.now())));
}

function push(entry: Entry): Promise<void> {
  if (entry.running) return entry.running;
  clearTimeout(entry.timer);
  if (entry.state === "ended" || entries.get(entry.draft.id) !== entry) return Promise.resolve();
  let request = entry.unanswered;
  if (!request) {
    // An emptied title is not sent; the rest of the note still is.
    const sent: Draft = entry.draft.title.trim() ? entry.draft : {...entry.draft, title: entry.base.title};
    if (FIELDS.every(field => entry.base[field] === sent[field])) return Promise.resolve();
    request = {base: entry.base, sent, operation: crypto.randomUUID()};
    entry.unanswered = request;
  }
  const {base, sent, operation} = request;
  entry.since = 0;
  entry.running = entry.send(base, sent, operation).then(result => {
    entry.unanswered = null; entry.tries = 0; entry.error = "";
    const got: Draft = sameText(result.body, sent.body) ? {...result, body: sent.body} : result;
    const next: Draft = {...got}, draft: Draft = {...got};
    // Typed on meanwhile: that stays in the editor, as typed on what was just sent. The next save brings the rest in.
    for (const field of FIELDS) if (entry.draft[field] !== sent[field]) { next[field] = sent[field]; draft[field] = entry.draft[field]; }
    entry.base = next; entry.draft = draft; entry.state = changed(entry) ? "pending" : "saved";
  }, (error: Error & {status?: number}) => {
    entry.error = error.message;
    if (error.status === undefined || error.status >= 500 || error.status === 429) {
      entry.state = "offline";
      // Without a known reason it reads as the missing connection.
      entry.error = whyWaiting(error);
      entry.tries++;
    } else {
      entry.unanswered = null;
      entry.state = error.status === 403 || error.status === 404 ? "ended" : "refused";
    }
  }).finally(() => {
    entry.running = null;
    if (entries.get(entry.draft.id) !== entry) return;
    if (entry.state === "saved") entries.delete(entry.draft.id);
    else if (entry.state === "offline") schedule(entry, Math.min(30000, 1000 * 2 ** entry.tries));
    else if (entry.state === "pending" && entry.draft.title.trim()) schedule(entry);
    tell(entry, true);
  });
  return entry.running;
}

/** Saves what is left now, before something that needs the saved state. Gives the saved note, or null if it is not. */
export async function flushNote(id: string): Promise<Draft | null> {
  const entry = entries.get(id);
  if (!entry) return null;
  for (let attempt = 0; attempt < 3 && entries.get(id) === entry; attempt++) await push(entry);
  return entries.get(id) === entry ? null : entry.draft;
}

/** Gives up what was not saved: the editor takes `now`. */
export function drop(id: string, now: Draft) {
  const entry = entries.get(id);
  if (!entry) return;
  clearTimeout(entry.timer);
  entries.delete(id);
  Object.assign(entry, {base: now, draft: now, state: "saved", error: ""});
  tell(entry);
}

/** Whether she may no longer write it, said by whoever learns of it first. */
export function endNote(id: string) {
  const entry = entries.get(id);
  if (entry) { clearTimeout(entry.timer); entry.state = "ended"; entry.unanswered = null; tell(entry); }
}

if (typeof window !== "undefined") {
  const all = () => entries.forEach(entry => void push(entry));
  addEventListener("pagehide", all);
  addEventListener("online", all);
  document.addEventListener("visibilitychange", () => { if (document.hidden) all(); });
  // The page goes: what is left is sent right away. The browser asks her to stay where that may not reach the server.
  addEventListener("beforeunload", event => {
    for (const entry of entries.values()) {
      if (entry.state !== "pending" || entry.running || !entry.draft.title.trim()
        || new Blob([entry.base.body, entry.draft.body]).size > 50000) event.preventDefault();
      void push(entry);
    }
  });
}
