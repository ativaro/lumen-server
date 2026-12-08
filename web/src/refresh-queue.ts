// The caller reports failures; this queue coalesces events and permits later retries. `pause` is the rest between
// two reads: what arrives during it waits that long.
export function refreshQueue(refresh: () => Promise<void>, pause = 250) {
  let disposed = false, running = false, pending = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const settled = () => {
    running = false;
    if (!disposed) timer = setTimeout(() => {
      timer = undefined;
      if (pending) request();
    }, pause);
  };
  const request = () => {
    if (disposed) return;
    pending = true;
    if (running || timer !== undefined) return;
    pending = false;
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
