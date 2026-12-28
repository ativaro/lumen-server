import { accountFetch } from "./account-request.ts";
import { useCallback, useEffect, useRef, useState } from "react";
import { csrf } from "./api";
import { liveStream } from "./live-refresh";

/** A signal counts this long; a person who goes on writing repeats it sooner than that. */
const FOR = 6000, EVERY = 3000;

/**
 * Who writes in the open chat right now, never oneself: told by the chat's own stream, kept only while the page is on
 * view, stored nowhere. `newest` is the last message of the chat: whoever wrote it writes no more, whatever a signal
 * still says. `say(words)` tells the others that this person writes, at most every few seconds and only while there are
 * words.
 */
export function useWriting(chat: string, newest?: { sender: string; seq: number }) {
  const [until, setUntil] = useState<Record<string, number>>({});
  const last = useRef({ chat: "", at: 0 });
  useEffect(() => {
    setUntil({});
    if (!chat) return;
    let source: ReturnType<typeof liveStream> | null = null;
    const open = () => {
      source = liveStream(`/api/chats/${chat}/typing`, events => {
        events.onmessage = event => setUntil(old => ({ ...old, [event.data]: Date.now() + FOR }));
        // The server says this person is no longer in the chat.
        events.addEventListener("revoked", () => { source?.close(); source = null; });
      });
    };
    const visible = () => {
      if (document.hidden) { source?.close(); source = null; setUntil({}); } else if (!source) open();
    };
    visible();
    document.addEventListener("visibilitychange", visible);
    return () => { document.removeEventListener("visibilitychange", visible); source?.close(); };
  }, [chat]);
  // Each one goes when its time is up.
  useEffect(() => {
    const times = Object.values(until);
    if (!times.length) return;
    const timer = setTimeout(() => setUntil(old => {
      const now = Date.now(), rest = Object.entries(old).filter(([, at]) => at > now);
      return rest.length === Object.keys(old).length ? old : Object.fromEntries(rest);
    }), Math.max(0, Math.min(...times) - Date.now()) + 20);
    return () => clearTimeout(timer);
  }, [until]);
  useEffect(() => { if (newest) setUntil(old => newest.sender in old ? Object.fromEntries(Object.entries(old).filter(([id]) => id !== newest.sender)) : old); }, [newest?.seq, newest?.sender]);
  const say = useCallback((words: string) => {
    const now = Date.now();
    if (!chat || !words.trim() || last.current.chat === chat && now - last.current.at < EVERY) return;
    last.current = { chat, at: now };
    // Not through `api`: a write there lets go of what the page keeps, and this one changes nothing the page shows.
    void accountFetch(`/api/chats/${chat}/typing`, { method: "POST", headers: { "Content-Type": "application/json", ...(csrf ? { "X-Lumen-CSRF": csrf } : {}) }, body: "{}" }).catch(() => undefined);
  }, [chat]);
  return { who: Object.keys(until), say };
}
