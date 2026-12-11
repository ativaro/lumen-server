// What this page is sending. An entry shows at once and keeps its key, so that sending it again stores nothing twice;
// one person's entries of one chat leave one after the other, in the order they were written: one that did not go holds
// back what was written after it, until it is sent again or discarded. Without a connection nothing is refused: the
// entry waits and goes by itself once there is one. The list outlives the Chat page (another app does not stop a
// sending) and a change of account in this tab; what has not left is also kept on the device, so a reload forgets none.
// So is what has not been sent at all (words, what goes with them, a picked file); "Abmelden" takes all of it away.
export type Outgoing = { key: string; owner: string; chat: string; seq?: number; error?: string; held?: boolean };
// Nobody waits behind what another account wrote here: that one cannot see it, so could neither send nor discard it.
const line = (entry: Outgoing) => entry.owner + "/" + entry.chat;

/** Where the device keeps what has not left; `left` hands over what pages that are gone kept, oldest first. */
export type Kept<T> = { put(entry: T): unknown; delete(key: string): unknown; left(owner: string): Promise<T[]> };

export function createOutbox<T extends Outgoing>(
  /** Sends one entry and answers its place in the chat. */
  deliver: (entry: T) => Promise<number>,
  /** What the entry says after it did not go. */
  refused: (error: unknown, entry: T) => Promise<Partial<T>>,
  /** Whether it did not go only for want of a connection, and the wait for the next try. */
  away?: { is: (error: unknown) => boolean; wait: () => Promise<unknown> },
  device?: Kept<T>,
) {
  let entries: readonly T[] = [];
  const listeners = new Set<() => void>();
  const busy = new Set<string>();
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
      if (!entry || entry.error !== undefined) break;
      try { patch(entry.key, { seq: await deliver(entry), held: undefined } as Partial<T>); }
      catch (error) {
        if (away?.is(error)) {
          patch(entry.key, { held: true } as Partial<T>);
          await away.wait();
          // On its way again: until it is there it can be neither changed nor discarded.
          patch(entry.key, { held: undefined } as Partial<T>);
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
    async restore(owner: string) {
      const found = (await device?.left(owner) ?? []).filter(row => !entries.some(old => old.key === row.key))
        .map(row => ({ ...row, held: undefined, progress: undefined }) as T);
      if (!found.length) return;
      set([...found, ...entries]);
      start(found);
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
}
/** Everything of this account in the browser's storage goes, and nothing of it is written from here on. */
export function leave(owner: string) {
  away.add(owner);
  for (let index = localStorage.length - 1; index >= 0; index--) {
    const key = localStorage.key(index)!;
    if (key.startsWith("lumen:chat-") && key.split(":")[2] === owner) localStorage.removeItem(key);
  }
}

/** One store of one database of this device; one operation after the other, so that a later state is never
 *  overtaken by an earlier one. */
function database(name: string, kept: string, options?: IDBObjectStoreParameters) {
  let before: Promise<unknown> = Promise.resolve();
  return function run<R = unknown>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest): Promise<R> {
    const done = before.then(() => new Promise<R>((ok, fail) => {
      const opening = indexedDB.open(name, 1);
      opening.onupgradeneeded = () => opening.result.createObjectStore(kept, options);
      opening.onerror = () => fail(opening.error);
      opening.onsuccess = () => {
        const db = opening.result;
        try {
          const transaction = db.transaction(kept, mode), request = work(transaction.objectStore(kept));
          transaction.oncomplete = () => { db.close(); ok(request.result); };
          transaction.onabort = () => { db.close(); fail(transaction.error); };
        } catch (error) { db.close(); fail(error); }
      };
    }));
    before = done.catch(() => undefined);
    return done;
  };
}

/** One value per account and chat, in a database of its own: the file or recording picked and not sent yet (the
 *  browser's storage cannot hold one), and the copy of a chat for reading without a connection. */
export function chatStore<T>(name = "lumen-chat-picked") {
  const run = database(name, "picked");
  const of = (owner: string) => IDBKeyRange.bound(owner + "/", owner + "/\uffff");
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
export function deviceStore<T extends Outgoing & { created: string }>(name = "lumen-chat-unsent") {
  const page = String(Math.random());
  // Held for as long as this page lives, so that other pages leave what it keeps alone.
  void globalThis.navigator?.locks?.request(name + page, () => new Promise<never>(() => undefined));
  const run = database(name, "unsent", { keyPath: "entry.key" });
  const put = (entry: T) => away.has(entry.owner) ? Promise.resolve() : run("readwrite", store => store.put({ page, entry })).catch(() => undefined);
  const remove = (key: string) => run("readwrite", store => store.delete(key)).catch(() => undefined);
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
    left: (owner: string): Promise<T[]> => navigator.locks ? navigator.locks.request(name, () => take(owner)) : take(owner),
    /** The keys of what of this account has not left, whichever page kept it. */
    waiting: async (owner: string) => (await of(owner)).map(row => row.entry.key),
    forget: async (owner: string) => { for (const row of await of(owner)) await remove(row.entry.key); },
  };
}
