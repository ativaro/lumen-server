import { sha256 } from "hash-wasm";
import { useLayoutEffect, useRef, useState } from "react";
import { api } from "./api";
import { gone } from "./read-requests";
import { refreshQueue } from "./refresh-queue";

type Tail = { id: string; state: string; prefix: string; result: string };
type Change = { created: string; checked: () => void; refresh: () => void };
type Reader = (change: Change) => void;
const readers = new Map<string, Set<Reader>>();

// The event carries no words. Only a view displaying this answer needs to read anything.
export function readProgress(id: string, change: Change) {
  readers.get(id)?.forEach(read => read(change));
}

export function useRunningAnswer(id: string, state: string, base?: string | null) {
  const [answer, setAnswer] = useState<{ result?: string | null; updated?: string }>({ result: base });
  const current = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (!id) return;
    if (state === "running") {
      current.current = base ?? "";
      setAnswer({ result: base });
    }
    const controller = new AbortController(), { signal } = controller;
    const read = (bytes: number) => api<Tail>(`/tasks/${id}?progress=${bytes}`, undefined, undefined, signal);
    let change: Change;
    const queue = refreshQueue(async () => {
      const before = current.current, { created, checked, refresh } = change;
      if (before === null) return;
      try {
        const bytes = new TextEncoder().encode(before);
        let tail = await read(bytes.length);
        let start = before;
        // Also works on HTTP, where the browser does not provide crypto.subtle.
        if (before && tail.prefix !== await sha256(bytes)) {
          start = "";
          tail = await read(0);
        }
        if (signal.aborted) return;
        if (tail.id !== id || tail.state !== "running" || !tail.prefix) return refresh();
        // A full read advanced or replaced the answer while the suffix was in flight.
        if (current.current !== before) return queue.request();
        checked();
        current.current = start + tail.result;
        setAnswer({ result: current.current, updated: created });
      } catch (error) {
        if (signal.aborted) return;
        if (gone(error)) {
          current.current = null;
          setAnswer({});
        }
        refresh();
      }
    }, 0);
    // New words for a view that does not hold the run as writing: it missed a change, and reads the ordinary way.
    const receive: Reader = next => { if (state !== "running") return next.refresh(); change = next; queue.request(); };
    const views = readers.get(id) ?? new Set<Reader>();
    views.add(receive);
    readers.set(id, views);
    return () => {
      current.current = null;
      views.delete(receive);
      if (!views.size) readers.delete(id);
      queue.dispose();
      controller.abort();
    };
  }, [id, state]);

  // Full reads (steps, reconnection, returning to the tab) may trail the words already on screen.
  useLayoutEffect(() => {
    if (current.current !== null && !current.current.startsWith(base ?? "")) {
      current.current = base ?? "";
      setAnswer({ result: base });
    }
  }, [base]);
  return id && state === "running" ? answer : { result: base };
}
