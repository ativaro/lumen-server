import { forgetReads } from "./read-requests.ts";
// One stream state per page. Consumers share invalidations and poll only while offline.
let connected = false;
const listeners = new Set<(kind?: string) => void>();
export const liveConnected = () => connected;
export function invalidateLive(kind: string) { for (const listener of listeners) listener(kind); }
export function liveChanged(value: boolean, kind?: string) {
  const opened = value && !connected;
  connected = value;
  // A running answer says "task.changed" over and over, a notification changes only itself, and a message in a chat
  // ("chat.changed", often in a busy house) changes only the chat, which is never kept: none of these takes anything
  // from a kept list. Anything else, or what happened while the stream was away, may have.
  if (opened || kind && !/^(task\.(changed|created)|notification\.|chat\.)/.test(kind)) forgetReads();
  if (opened || kind) for (const listener of listeners) listener(kind);
}
/** An event stream that comes back. The browser tries again by itself after a lost connection, but closes an EventSource
 *  for good once something else than its events answers, a gateway during an update above all: then a new one is opened
 *  after a moment. `listen` wires up each of them; one that closes itself (`source.close()`) is not opened again. */
export function liveStream(url: string, listen: (source: EventSource) => void) {
  let source: EventSource, again: ReturnType<typeof setTimeout> | undefined;
  const open = () => {
    const opened = source = new EventSource(url);
    // 2 is CLOSED.
    opened.addEventListener("error", () => { if (opened.readyState === 2) again = setTimeout(open, 5000); });
    listen(opened);
  };
  open();
  return { close: () => { clearTimeout(again); source.close(); } };
}
export function liveRefresh(refresh: () => void, interval: number, accepts: (kind: string) => boolean, checkAuthority = false) {
  const changed = (kind?: string) => { if (!kind || accepts(kind)) refresh(); };
  listeners.add(changed);
  const timer = setInterval(() => { if ((!connected || checkAuthority) && !document.hidden) refresh(); }, interval);
  return () => { listeners.delete(changed); clearInterval(timer); };
}
