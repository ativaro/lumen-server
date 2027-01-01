// Share concurrent reads. A few lists a page shows are also kept, in memory only: a page the person returns to shows
// its last state at once and reads again behind it. Nothing else is kept (photos, mail, vault, chat).
const keeps = /^\/(me$|conversations$|tasks\/[^/?]+\/history$|documents\?|note-collections(\?|$)|project-collections[/?]|code-library\?|bookmarks$|drive\/browse\?|files-storage$|photos\/settings$)/;
const last = new Map<string, unknown>();
export const lastRead = <T>(key: string) => structuredClone(last.get(key)) as T | undefined;
export const forgetReads = () => last.clear();
/** The server refused or no longer has it: what a page still shows of it has to go. */
export const gone = (error: unknown) => [401, 403, 404].includes((error as { status?: number }).status ?? 0);
type Read = { controller: AbortController; promise: Promise<unknown>; readers: number };
const pending = new Map<string, Read>();
const active = new Set<Read>();

export function invalidateReads(abort = false) {
  // `abort`: the session changed, so nothing that was read before it stays.
  if (abort) { for (const entry of active) entry.controller.abort(); forgetReads(); }
  pending.clear();
}

export function readRequest<T>(key: string, load: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal): Promise<T> {
  if (signal?.aborted) return Promise.reject(signal.reason);
  let entry = pending.get(key);
  if (!entry) {
    const controller = new AbortController();
    entry = { controller, readers: 0, promise: Promise.resolve().then(() => load(controller.signal)) };
    const created = entry;
    pending.set(key, created);
    active.add(created);
    // A read that a write or another session has overtaken (no longer pending) is not kept.
    void created.promise.then(value => {
      if (pending.get(key) !== created || !keeps.test(key)) return;
      last.delete(key); last.set(key, value);
      // the newest 60 reads; a size bound if one list ever grows too large to hold that often.
      if (last.size > 60) last.delete(last.keys().next().value!);
    }, error => {
      const status = (error as { status?: number }).status;
      if (status === 401 || status === 403) forgetReads();
      else if (status === 404) last.delete(key);
    });
    void created.promise.finally(() => {
      active.delete(created);
      if (pending.get(key) === created) pending.delete(key);
    }).catch(() => {});
  }
  const shared = entry;
  shared.readers++;
  return new Promise<T>((resolve, reject) => {
    let finished = false;
    function finish() {
      if (finished) return false;
      finished = true;
      signal?.removeEventListener('abort', abort);
      shared.controller.signal.removeEventListener('abort', upstreamAbort);
      if (--shared.readers === 0) {
        if (pending.get(key) === shared) pending.delete(key);
        shared.controller.abort();
      }
      return true;
    }
    function abort() { if (finish()) reject(signal?.reason); }
    function upstreamAbort() { if (finish()) reject(shared.controller.signal.reason); }
    signal?.addEventListener('abort', abort, { once: true });
    shared.controller.signal.addEventListener('abort', upstreamAbort, { once: true });
    shared.promise.then(value => {
      if (!finish()) return;
      try { resolve(structuredClone(value) as T); } catch (error) { reject(error); }
    }, error => { if (finish()) reject(error); });
  });
}
