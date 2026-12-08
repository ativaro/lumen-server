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
export function liveRefresh(refresh: () => void, interval: number, accepts: (kind: string) => boolean, checkAuthority = false) {
  const changed = (kind?: string) => { if (!kind || accepts(kind)) refresh(); };
  listeners.add(changed);
  const timer = setInterval(() => { if ((!connected || checkAuthority) && !document.hidden) refresh(); }, interval);
  return () => { listeners.delete(changed); clearInterval(timer); };
}
