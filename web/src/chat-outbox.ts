// What this page is sending. An entry shows at once and keeps its key, so that sending it again stores nothing twice;
// one chat's entries leave one after the other, in the order they were written: one that did not go holds back what was
// written after it, until it is sent again or discarded. The list outlives the Chat page (another app does not stop a
// sending), not a reload.
// memory only, a reload forgets what has not left; keeping it on the device is the offline step.
export type Outgoing = { key: string; chat: string; seq?: number; error?: string };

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
  async function leave(chat: string) {
    if (busy.has(chat)) return;
    busy.add(chat);
    for (;;) {
      // The oldest of this chat that is not stored yet. Refused, it waits for the person, and what follows with it.
      const entry = entries.find(row => row.chat === chat && row.seq === undefined);
      if (!entry || entry.error !== undefined) break;
      try { patch(entry.key, { seq: await deliver(entry) } as Partial<T>); }
      catch (error) { patch(entry.key, await refused(error, entry).catch(() => ({ error: (error as Error).message }) as Partial<T>)); }
    }
    busy.delete(chat);
  }
  return {
    patch,
    all: () => entries,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    add(entry: T) { set([...entries, entry]); void leave(entry.chat); },
    /** The same entry once more, with its key. */
    again(key: string, change: Partial<T>) {
      const entry = entries.find(row => row.key === key);
      if (entry?.error === undefined) return;
      patch(key, { ...change, error: undefined });
      void leave(entry.chat);
    },
    drop(gone: (entry: T) => boolean) {
      const lost = entries.filter(gone);
      if (!lost.length) return;
      set(entries.filter(entry => !lost.includes(entry)));
      // What waited behind a discarded one goes now.
      for (const chat of new Set(lost.map(entry => entry.chat))) void leave(chat);
    },
  };
}
