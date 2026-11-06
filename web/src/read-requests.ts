// Share only concurrent reads. Completed results never outlive their callers.
type Read = { controller: AbortController; promise: Promise<unknown>; readers: number };
const pending = new Map<string, Read>();
const active = new Set<Read>();

export function invalidateReads(abort = false) {
  if (abort) for (const entry of active) entry.controller.abort();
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
