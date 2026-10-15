// The caller reports failures; this queue coalesces events and permits later retries.
export function refreshQueue(refresh: () => Promise<void>) {
  let disposed = false, running = false, pending = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const settled = () => {
    running = false;
    if (!disposed) timer = setTimeout(() => {
      timer = undefined;
      if (pending) request();
    }, 250);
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
