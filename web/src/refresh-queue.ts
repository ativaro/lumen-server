// The caller reports failures; this queue coalesces events and permits later retries. `pause` is the rest between
// two reads: what arrives during it waits that long, unless the request is `now`: an event that ends something
// (a finished answer) is read at once, after the read in flight if there is one.
export function refreshQueue(refresh: () => Promise<void>, pause = 250) {
  let disposed = false, running = false, pending = false, urgent = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const settled = () => {
    running = false;
    if (disposed) return;
    if (urgent) { request(); return; }
    timer = setTimeout(() => {
      timer = undefined;
      if (pending) request();
    }, pause);
  };
  const request = (now = false) => {
    if (disposed) return;
    pending = true;
    urgent ||= now;
    if (running) return;
    if (timer !== undefined) {
      if (!urgent) return;
      clearTimeout(timer);
      timer = undefined;
    }
    pending = urgent = false;
    running = true;
    void refresh().then(settled, settled);
  };
  return {
    request,
    dispose() {
      disposed = true;
      clearTimeout(timer);
    },
  };
}

/** Work one after another: each starts when the one before is done, whatever came of that. The answer of a call
 *  with no work settles when all handed in so far is done. */
export function inTurn() {
  let last: Promise<unknown> = Promise.resolve();
  return (work?: () => Promise<unknown>) => work ? last = last.then(work).catch(() => undefined) : last;
}
