// What this page is sending. An entry shows at once and keeps its key, so that sending it again stores nothing twice;
// one person's entries of one chat leave one after the other, in the order they were written: one that did not go holds
// back what was written after it, until it is sent again or discarded. The list outlives the Chat page (another app does
// not stop a sending) and a change of account in this tab, not a reload.
// memory only, a reload forgets what has not left; keeping it on the device is the offline step.
export type Outgoing = { key: string; owner: string; chat: string; seq?: number; error?: string };
// Nobody waits behind what another account wrote here: that one cannot see it, so could neither send nor discard it.
const line = (entry: Outgoing) => entry.owner + "/" + entry.chat;

export function createOutbox<T extends Outgoing>(
  /** Sends one entry and answers its place in the chat. */
  deliver: (entry: T) => Promise<number>,
  /** What the entry says after it did not go. */
  refused: (error: unknown, entry: T) => Promise<Partial<T>>,
) {
  let entries: readonly T[] = [];
  const listeners = new Set<() => void>();
  const busy = new Set<string>();
  const set = (next: readonly T[]) => { entries = next; for (const listener of listeners) listener(); };
  const patch = (key: string, change: Partial<T>) => set(entries.map(entry => entry.key === key ? { ...entry, ...change } : entry));
  async function leave(queue: string) {
    if (busy.has(queue)) return;
    busy.add(queue);
    for (;;) {
      // The oldest of this line that is not stored yet. Refused, it waits for the person, and what follows with it.
      const entry = entries.find(row => line(row) === queue && row.seq === undefined);
      if (!entry || entry.error !== undefined) break;
      try { patch(entry.key, { seq: await deliver(entry) } as Partial<T>); }
      catch (error) { patch(entry.key, await refused(error, entry).catch(() => ({ error: (error as Error).message }) as Partial<T>)); }
    }
    busy.delete(queue);
  }
  return {
    patch,
    all: () => entries,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    add(entry: T) { set([...entries, entry]); void leave(line(entry)); },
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
      // What waited behind a discarded one goes now.
      for (const queue of new Set(lost.map(line))) void leave(queue);
    },
  };
}
