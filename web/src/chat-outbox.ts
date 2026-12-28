import { pcmWav } from "./audio.ts";
import { each, together } from "./chat-files.ts";
import type { Waiting } from "./chat";

// What this page is sending. An entry shows at once and keeps its key, so that sending it again stores nothing twice;
// one person's entries of one chat leave one after the other, in the order they were written: one that did not go holds
// back what was written after it, until it is sent again or discarded. Without a connection nothing is refused: the
// entry waits and goes by itself once there is one; where it is known why it waits, `held` is that sentence. The list outlives the Chat page (another app does not stop a
// sending) and a change of account in this tab; what has not left is also kept on the device, so a reload forgets none.
// So is what has not been sent at all (words, what goes with them, a picked file); "Abmelden" takes all of it away.
export type Outgoing = { key: string; owner: string; chat: string; seq?: number; error?: string; held?: boolean | string;
  /** A line of its own within its chat: it waits behind nothing and holds nothing back. */ lane?: string };
// Nobody waits behind what another account wrote here: that one cannot see it, so could neither send nor discard it.
const line = (entry: Outgoing) => entry.owner + "/" + entry.chat + (entry.lane ? "/" + entry.lane : "");

/** Where the device keeps what has not left; `left` hands over what pages that are gone kept, oldest first. */
export type Kept<T> = { put(entry: T): unknown; delete(key: string): unknown; left(owner: string): Promise<T[]> };

export function createOutbox<T extends Outgoing>(
  /** Sends one entry and answers its place in the chat. */
  deliver: (entry: T) => Promise<number>,
  /** What the entry says after it did not go. */
  refused: (error: unknown, entry: T) => Promise<Partial<T>>,
  /** Whether it did not go only for want of a connection (or why it waits, where that is known), and the wait for the
   *  next try. */
  retry?: { is: (error: unknown) => boolean | string; wait: () => Promise<unknown> },
  device?: Kept<T>,
) {
  let entries: readonly T[] = [];
  const listeners = new Set<() => void>();
  const busy = new Set<string>();
  const restoring = new Map<string, Promise<void>>();
  const set = (next: readonly T[]) => { entries = next; for (const listener of listeners) listener(); };
  function patch(key: string, change: Partial<T>) {
    set(entries.map(entry => entry.key === key ? { ...entry, ...change } : entry));
    const entry = entries.find(row => row.key === key);
    // Only how far a file is changes nothing worth writing again.
    if (!entry || Object.keys(change).join() === "progress") return;
    if (entry.seq === undefined) device?.put(entry); else device?.delete(key);
  }
  async function leave(queue: string) {
    if (busy.has(queue)) return;
    busy.add(queue);
    for (;;) {
      // The oldest of this line that is not stored yet. Refused, it waits for the person, and what follows with it.
      const entry = entries.find(row => line(row) === queue && row.seq === undefined);
      if (!entry || restoring.has(entry.owner) || entry.error !== undefined || entry.held) break;
      try { patch(entry.key, { seq: await deliver(entry), held: undefined } as Partial<T>); }
      catch (error) {
        const held = retry?.is(error);
        if (retry && held) {
          patch(entry.key, { held } as Partial<T>);
          // The waiting entry holds the line by itself. Discarding it frees the next one even before we reconnect.
          busy.delete(queue);
          await retry.wait();
          if (!entries.some(row => row.key === entry.key)) return;
          // On its way again: until it is there it can be neither changed nor discarded.
          patch(entry.key, { held: undefined } as Partial<T>);
          return void leave(queue);
        } else patch(entry.key, { held: undefined, ...await refused(error, entry).catch(() => ({ error: (error as Error).message }) as Partial<T>) });
      }
    }
    busy.delete(queue);
  }
  const start = (list: readonly T[]) => { for (const queue of new Set(list.map(line))) void leave(queue); };
  return {
    patch,
    all: () => entries,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    add(entry: T) { set([...entries, entry]); device?.put(entry); void leave(line(entry)); },
    /** The same entry once more, with its key. */
    again(key: string, change: Partial<T>) {
      const entry = entries.find(row => row.key === key);
      if (entry?.error === undefined) return;
      patch(key, { ...change, error: undefined });
      void leave(line(entry));
    },
    drop(gone: (entry: T) => boolean) {
      const lost = entries.filter(gone);
      if (!lost.length) return;
      set(entries.filter(entry => !lost.includes(entry)));
      for (const entry of lost) device?.delete(entry.key);
      // What waited behind a discarded one goes now.
      start(lost);
    },
    /** What this person wrote in a page that is gone, and what did not leave it. */
    restore(owner: string) {
      // Choosing a chat and resuming the app may ask together. New words are kept immediately behind the
      // entries of a page that is gone, even when a file picker finishes first.
      const pending = restoring.get(owner);
      if (pending) return pending;
      const read = (async () => {
        const left = await device?.left(owner) ?? [];
        if (away.has(owner)) return;
        const found = left.filter(row => row.owner === owner && !entries.some(old => old.key === row.key))
          .map(row => ({ ...row, held: undefined, progress: undefined }) as T);
        if (found.length) set([...found, ...entries]);
      })().finally(() => restoring.delete(owner)).then(() => start(entries.filter(row => row.owner === owner)));
      restoring.set(owner, read);
      return read;
    },
  };
}

/** Accounts that signed out on this device: nothing more of theirs is written until they are back.
 *  a page that never noticed the sign-out keeps nothing of theirs until it is loaded again. */
const away = new Set<string>();
export const back = (owner: string) => { away.delete(owner); };

// What is typed and picked, in the browser's storage under the account and the chat: the words as they are ("draft"),
// the rest as JSON.
const at = (kind: string, owner: string, chat: string) => `lumen:chat-${kind}:${owner}:${chat}`;

// The app around the page (the window of Lumen Desktop, the iPhone app) throws the browser's storage away when it ends.
// Where it offers `lumenKept`, it keeps one text per account for the page: the words and what refers to them, and what
// has not left, never a file. The app knows whose it is (the account it is paired with); the page cannot ask for another.
// `get` answers what it kept (an empty text: nothing) and rejects when it cannot read it, never "nothing" for a failure.
// `set` may answer whether it kept the text: `false` or a refusal means it did not.
type AppStore = { get(): Promise<string>; set(text: string): unknown };
const app = () => (globalThis as { lumenKept?: AppStore }).lumenKept;
// Nothing goes to the app before the page has read what it kept: it would write over it.
let taken = false, account = "", adopted: Outgoing[] = [], waiting: ReturnType<typeof setTimeout> | undefined;
// What has not left, as it goes to the app.
const unsent = new Map<string, Outgoing>();
/** The app's text follows what the page keeps, a moment later and once for a burst of keystrokes. */
function follow(owner: string) {
  if (!taken || !app() || away.has(owner)) return;
  account = owner;
  clearTimeout(waiting);
  waiting = setTimeout(give, 250);
}
function give() {
  clearTimeout(waiting);
  if (!taken || !account || away.has(account)) return;
  const local: Record<string, string> = {};
  for (let index = 0; index < localStorage.length; index++) {
    const key = localStorage.key(index)!;
    if (key.startsWith("lumen:chat-") && key.split(":")[2] === account) local[key] = localStorage.getItem(key)!;
  }
  const rows = [...unsent.values()].filter(row => row.owner === account);
  try { answered(app()?.set(Object.keys(local).length || rows.length ? JSON.stringify({ v: 1, owner: account, local, unsent: rows }) : "")); }
  catch { failing = true; }
}
// The last write to the app did not go through (`set` answered `false` or was refused): until one does, it keeps nothing.
let failing = false;
const answered = (result: unknown) => { Promise.resolve(result).then(done => { failing = done === false; }, () => { failing = true; }); };
/** Whether the app around this page keeps words and unsent messages over its restart: it offers the store, the page has
 *  read it and the last write went through. Otherwise the page asks before closing as it does without a store. */
export const appKeeps = () => taken && !failing;
const within = <V,>(work: Promise<V>, ms: number) => new Promise<V>((ok, fail) => {
  const timer = setTimeout(() => fail(new Error("no answer")), ms);
  work.then(ok, fail).finally(() => clearTimeout(timer));
});
/** What the app kept, taken up where the page holds nothing yet: the words and what refers to them go back into the
 *  browser's storage, and what had not left is handed to the device store (`left`). The account it belongs to, or
 *  `null` for an app without the store, an unreadable one, or nothing kept. */
export async function takeFromApp(): Promise<{ owner: string; unsent: Outgoing[] } | null> {
  const store = app();
  if (!store || taken) return null;
  let text: string;
  try { text = await within(store.get(), 5000); } catch { return null; }
  taken = true;
  // What is left of the last moments goes when the page is closed or put away (an app in the background may be ended there).
  if (typeof addEventListener === "function") { addEventListener("beforeunload", give); addEventListener("pagehide", give); }
  if (typeof document !== "undefined") document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") give(); });
  let copy: { v?: number; owner?: unknown; local?: Record<string, unknown>; unsent?: Outgoing[] } | null = null;
  try { copy = text ? JSON.parse(text) : null; } catch { /* What is no text of ours is nothing. */ }
  const owner = copy?.v === 1 && typeof copy.owner === "string" ? copy.owner : "";
  if (!copy || !owner || away.has(owner)) return null;
  account = owner;
  for (const [key, words] of Object.entries(copy.local ?? {})) {
    if (key.startsWith("lumen:chat-") && key.split(":")[2] === owner && typeof words === "string" && localStorage.getItem(key) === null) {
      try { localStorage.setItem(key, words); } catch { /* A full store keeps what it has. */ }
    }
  }
  adopted = (Array.isArray(copy.unsent) ? copy.unsent : []).filter(row => row?.owner === owner && typeof row.key === "string");
  return { owner, unsent: adopted };
}
export function read<T = string>(kind: string, owner: string, chat = ""): T | null {
  try {
    const found = localStorage.getItem(at(kind, owner, chat));
    return found === null ? null : (kind === "draft" ? found : JSON.parse(found)) as T;
  } catch { return null; }
}
/** Keeps a value, or with nothing (null, no words) takes it away. */
export function write(kind: string, owner: string, chat: string, value: unknown) {
  if (away.has(owner)) return;
  try {
    if (value === null || value === "") localStorage.removeItem(at(kind, owner, chat));
    else localStorage.setItem(at(kind, owner, chat), kind === "draft" ? String(value) : JSON.stringify(value));
  } catch { /* A full store keeps the older value. */ }
  follow(owner);
}
/** Everything of this account in the browser's storage goes, and nothing of it is written from here on. */
export function leave(owner: string) {
  away.add(owner);
  for (let index = localStorage.length - 1; index >= 0; index--) {
    const key = localStorage.key(index)!;
    if (key.startsWith("lumen:chat-") && key.split(":")[2] === owner) localStorage.removeItem(key);
  }
  for (const [key, row] of unsent) if (row.owner === owner) unsent.delete(key);
  // At once: the sign-out must not wait for the next quiet moment, and it does not wait for a read that went wrong either.
  if (app() && (!account || account === owner)) { clearTimeout(waiting); try { app()?.set(""); } catch { /* The app keeps what it kept. */ } }
}

/** Reuse the connection so a picker change starts its transaction before the page can leave.
 *  IndexedDB orders conflicting transactions on the same store in creation order. */
function database(name: string, kept: string, options?: IDBObjectStoreParameters) {
  let connection: Promise<IDBDatabase> | undefined;
  function open() {
    return new Promise<IDBDatabase>((ok, fail) => {
      const opening = indexedDB.open(name, 1);
      opening.onupgradeneeded = () => opening.result.createObjectStore(kept, options);
      opening.onerror = () => fail(opening.error);
      opening.onsuccess = () => {
        const db = opening.result;
        db.onversionchange = db.onclose = () => { db.close(); connection = undefined; };
        ok(db);
      };
    });
  }
  return async function run<R = unknown>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest): Promise<R> {
    const db = await (connection ??= open().catch(error => { connection = undefined; throw error; }));
    return new Promise<R>((ok, fail) => {
      const transaction = db.transaction(kept, mode), request = work(transaction.objectStore(kept));
      transaction.oncomplete = () => ok(request.result);
      transaction.onabort = () => fail(transaction.error);
    });
  };
}

const of = (owner: string) => IDBKeyRange.bound(owner + "/", owner + "/\uffff");

// A week covers a weekend. Limit the local copy of a selection, never what can be sent.
const week = 7 * 86400000;
const most = 64 * 1024 ** 2;
const tooLarge = (value: Waiting) => (value.more ?? []).reduce((size, file) => size + file.size, value.file.size) > most;
/** The files of what waits that fit together into the local copy, in their order. */
const fitting = (value: Waiting) => { let free = most; return together(each(value).filter(row => row.file.size <= free && (free -= row.file.size) >= 0)); };
type Draft = { savedAt: number } & (Waiting | { pcm: Int16Array; name: string });
const expired = (row: Draft) => row.savedAt <= Date.now() - week || ("file" in row && tooLarge(row));

/** Files live at owner/chat. Until the recorder stops, keep just the new PCM blocks underneath
 *  that same key, in order, and at the key itself what is picked meanwhile. Rewriting a growing WAV four times a second
 *  would copy gigabytes. */
export function attachmentStore() {
  const run = database("lumen-chat-picked", "picked");
  // A page can leave immediately after a click. Commit while it is still here, without
  // waiting for a success event that the browser can discard on reload.
  const save = (change: (store: IDBObjectStore) => IDBRequest) => run("readwrite", store => {
    const request = change(store);
    store.transaction.commit?.();
    return request;
  }).catch(() => undefined);
  const range = (key: string) => IDBKeyRange.bound(key, key + "/\uffff");
  return {
    async get(owner: string, chat: string): Promise<Waiting | undefined> {
      const rows = await run<Draft[]>("readonly", store => store.getAll(range(owner + "/" + chat))).catch(() => []);
      if (away.has(owner)) return;
      const kept = rows.filter(row => !expired(row));
      const files = kept.flatMap(row => "file" in row ? each(row) : []);
      // A recording that did not end comes first: it was begun before anything lay beside it.
      const pieces = kept.flatMap(row => "pcm" in row ? [row] : []);
      if (pieces.length) {
        const blob = pcmWav(pieces.map(row => row.pcm));
        files.unshift({ file: new File([blob], pieces[0].name, { type: blob.type }), voice: Math.max(1, Math.round((blob.size - 44) / 32000)) });
      }
      return together(files) ?? undefined;
    },
    /** What waits in a chat from now on; `recording`: one of its own runs, whose pieces stay. */
    put(owner: string, chat: string, value: Waiting | null, recording = false) {
      if (away.has(owner)) return;
      const key = owner + "/" + chat;
      // A failed replacement (quota) must not resurrect an earlier selection. Commit the removal separately.
      void save(store => store.delete(recording ? key : range(key)));
      const keep = (row: Waiting | null) => { if (row) void save(store => store.put({ ...row, savedAt: Date.now() }, key)); };
      // A recording goes in by itself first: where the browser's store is full for what hangs on it, it stays.
      if (value?.voice && value.more?.length) keep(fitting({ ...value, more: undefined }));
      if (value) keep(fitting(value));
    },
    /** One block of a running recording; answers nothing when it was not stored. */
    part(owner: string, chat: string, name: string, index: number, pcm: Int16Array) {
      if (away.has(owner)) return;
      const key = owner + "/" + chat + "/" + String(index).padStart(6, "0");
      return save(store => store.put({ name, pcm, savedAt: Date.now() }, key));
    },
    clean() {
      void run("readwrite", store => {
        const scan = store.openCursor();
        scan.onsuccess = () => {
          const row = scan.result;
          if (!row) return;
          if (expired(row.value)) row.delete();
          row.continue();
        };
        return scan;
      }).catch(() => undefined);
    },
    forget: (owner: string) => run("readwrite", store => store.delete(of(owner))).catch(() => undefined),
  };
}

/** The copy of chats for reading without a connection. */
export function chatStore<T>(name = "lumen-chat-copy") {
  const run = database(name, "picked");
  return {
    get: (owner: string, chat: string) => run<T | undefined>("readonly", store => store.get(owner + "/" + chat)).catch(() => undefined),
    put(owner: string, chat: string, value: T | null) {
      if (away.has(owner)) return Promise.resolve();
      return run("readwrite", store => value ? store.put(value, owner + "/" + chat) : store.delete(owner + "/" + chat)).catch(() => undefined);
    },
    forget: (owner: string) => run("readwrite", store => store.delete(of(owner))).catch(() => undefined),
    /** What is kept for other chats than these goes. */
    async only(owner: string, chats: string[]) {
      const wanted = new Set(chats.map(chat => owner + "/" + chat));
      const keys = await run<IDBValidKey[]>("readonly", store => store.getAllKeys(of(owner))).catch(() => []);
      for (const key of keys) if (!wanted.has(String(key))) await run("readwrite", store => store.delete(key)).catch(() => undefined);
    },
  };
}

/** The device's store for what has not left; IndexedDB also holds files and recordings. Without it (no room, no
 *  storage) the page goes on with what it has in memory. */
export function deviceStore<T extends Outgoing & { created: string }>(name = "lumen-chat-unsent",
  /** What of an entry the app around the page may keep: never a file. */
  plain: (entry: T) => T = entry => entry) {
  const page = String(Math.random());
  // Held for as long as this page lives, so that other pages leave what it keeps alone.
  void globalThis.navigator?.locks?.request(name + page, () => new Promise<never>(() => undefined));
  const run = database(name, "unsent", { keyPath: "entry.key" });
  const put = (entry: T) => {
    if (away.has(entry.owner)) return Promise.resolve();
    unsent.set(entry.key, plain(entry));
    follow(entry.owner);
    return run("readwrite", store => store.put({ page, entry })).catch(() => undefined);
  };
  const remove = (key: string) => {
    follow(unsent.get(key)?.owner ?? account);
    unsent.delete(key);
    return run("readwrite", store => store.delete(key)).catch(() => undefined);
  };
  const rows = () => run<{ page: string; entry: T }[]>("readonly", store => store.getAll()).catch(() => []);
  const of = async (owner: string) => (await rows()).filter(row => row.entry.owner === owner);
  async function take(owner: string) {
    const kept = await of(owner);
    const alive = new Set((await navigator.locks?.query())?.held?.map(lock => lock.name));
    const found = kept.filter(row => row.page !== page && !alive.has(name + row.page))
      .map(row => row.entry).sort((a, b) => a.created.localeCompare(b.created));
    // This page's now: no other one takes them too.
    for (const entry of found) await put(entry);
    return found;
  }
  return {
    put,
    delete: remove,
    /** What a page that is gone left, and what the app kept over its restart. The device's own copy wins where it has one
     *  (a page loaded again keeps its files); the app's copy, which has none, fills in what the device does not have. */
    async left(owner: string): Promise<T[]> {
      const found = await (navigator.locks ? navigator.locks.request(name, () => take(owner)) : take(owner));
      const there = new Set((await of(owner)).map(row => row.entry.key));
      const back = (adopted as T[]).filter(row => row.owner === owner && !there.has(row.key));
      adopted = adopted.filter(row => row.owner !== owner);
      for (const entry of back) await put(entry);
      return [...found, ...back].sort((a, b) => a.created.localeCompare(b.created));
    },
    /** The keys of what of this account has not left, whichever page kept it. */
    waiting: async (owner: string) => (await of(owner)).map(row => row.entry.key),
    forget: async (owner: string) => {
      for (const [key, row] of unsent) if (row.owner === owner) unsent.delete(key);
      for (const row of await of(owner)) await remove(row.entry.key);
    },
  };
}

/** What another app shared with Lumen, until she has said where it goes or discards it. `public/sw.js` writes it here
 *  for nobody yet; the first signed-in page takes it as its account's, and no other account sees it. */
export type Shared = { text: string; files: File[] };
const shares = chatStore<Shared>("lumen-shared");
// The device was too full to make it hers: it still lies there for nobody, and goes with hers.
let unclaimed = false;
export function takeShared(owner: string) {
  const take = async () => {
    const mine = await shares.get(owner, ""), fresh = await shares.get("", "");
    if (!fresh) return mine;
    const both = { text: [mine?.text, fresh.text].filter(Boolean).join("\n"), files: [...mine?.files ?? [], ...fresh.files] };
    // Not written (a full device): it stays where it is for the next time.
    unclaimed = await shares.put(owner, "", both) === undefined;
    if (!unclaimed) await shares.put("", "", null);
    return both;
  };
  // Two windows that open at once take it one after the other, not twice.
  return navigator.locks ? navigator.locks.request("lumen-shared", take) : take();
}
export const dropShared = (owner: string) => Promise.all([shares.put(owner, "", null), unclaimed && shares.put("", "", null)]);
/** "Abmelden": hers goes, and what nobody has taken yet. */
export const forgetShared = (owner: string) => Promise.all([shares.forget(owner), shares.forget("")]);
