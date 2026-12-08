// What this page is sending. An entry shows at once and keeps its key, so that sending it again stores nothing twice;
// one chat's entries leave one after the other, in the order they were written. The list outlives the Chat page (another
// app does not stop a sending), not a reload.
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
  const turns = new Map<string, Promise<void>>();
  const set = (next: readonly T[]) => { entries = next; for (const listener of listeners) listener(); };
  const patch = (key: string, change: Partial<T>) => set(entries.map(entry => entry.key === key ? { ...entry, ...change } : entry));
  async function leave(key: string) {
    const entry = entries.find(row => row.key === key);
    // Discarded while it waited for its turn.
    if (!entry) return;
    try { patch(key, { seq: await deliver(entry) } as Partial<T>); }
    catch (error) { patch(key, await refused(error, entry).catch(() => ({ error: (error as Error).message }) as Partial<T>)); }
  }
  const line = ({ chat, key }: T) => { turns.set(chat, (turns.get(chat) ?? Promise.resolve()).then(() => leave(key))); };
  return {
    patch,
    all: () => entries,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    add(entry: T) { set([...entries, entry]); line(entry); },
    /** The same entry once more, with its key. */
    again(key: string, change: Partial<T>) {
      const entry = entries.find(row => row.key === key);
      if (!entry?.error) return;
      patch(key, { ...change, error: undefined });
      line(entry);
    },
    drop(gone: (entry: T) => boolean) { if (entries.some(gone)) set(entries.filter(entry => !gone(entry))); },
  };
}
