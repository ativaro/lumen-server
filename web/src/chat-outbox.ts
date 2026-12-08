// What this page is sending. An entry shows at once and keeps its key, so that sending it again stores nothing twice;
// one person's entries of one chat leave one after the other, in the order they were written: one that did not go holds
// back what was written after it, until it is sent again or discarded. Without a connection nothing is refused: the
// entry waits and goes by itself once there is one. The list outlives the Chat page (another app does not stop a
// sending) and a change of account in this tab; what has not left is also kept on the device, so a reload forgets none.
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

/** The device's store for what has not left; IndexedDB also holds files and recordings. Without it (no room, no
 *  storage) the page goes on with what it has in memory. */
export function deviceStore<T extends Outgoing & { created: string }>(name = "lumen-chat-unsent"): Kept<T> {
  const page = String(Math.random());
  // Held for as long as this page lives, so that other pages leave what it keeps alone.
  void globalThis.navigator?.locks?.request(name + page, () => new Promise<never>(() => undefined));
  let before: Promise<unknown> = Promise.resolve();
  // One after the other: a later state is never overtaken by an earlier one.
  function run<R>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<R>): Promise<R> {
    const done = before.then(() => new Promise<R>((ok, fail) => {
      const opening = indexedDB.open(name, 1);
      opening.onupgradeneeded = () => opening.result.createObjectStore("unsent", { keyPath: "entry.key" });
      opening.onerror = () => fail(opening.error);
      opening.onsuccess = () => {
        const db = opening.result;
        try {
          const transaction = db.transaction("unsent", mode), request = work(transaction.objectStore("unsent"));
          transaction.oncomplete = () => { db.close(); ok(request.result); };
          transaction.onabort = () => { db.close(); fail(transaction.error); };
        } catch (error) { db.close(); fail(error); }
      };
    }));
    before = done.catch(() => undefined);
    return done;
  }
  const put = (entry: T) => run("readwrite", store => store.put({ page, entry })).catch(() => undefined);
  async function take(owner: string) {
    const rows = await run<{ page: string; entry: T }[]>("readonly", store => store.getAll()).catch(() => []);
    const alive = new Set((await navigator.locks?.query())?.held?.map(lock => lock.name));
    const found = rows.filter(row => row.entry.owner === owner && row.page !== page && !alive.has(name + row.page))
      .map(row => row.entry).sort((a, b) => a.created.localeCompare(b.created));
    // This page's now: no other one takes them too.
    for (const entry of found) await put(entry);
    return found;
  }
  return {
    put,
    delete: key => run("readwrite", store => store.delete(key)).catch(() => undefined),
    left: owner => navigator.locks ? navigator.locks.request(name, () => take(owner)) : take(owner),
  };
}
