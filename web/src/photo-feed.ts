import type { Photo } from "./photos";

export type PhotoFeed = {
  sense?: {state:"ready" | "partial" | "starting" | "unavailable"; reason:string | null; searched:number; of:number; read:number};
  months?: {month:string; count:number}[];
  previous_cursor?: string | null;
  items: Photo[]; next_cursor: string | null; processor_ready: boolean };

export function appendPhotos(previous: Photo[], next: Photo[]) {
  const seen = new Set(previous.map(p => p.id));
  return [...previous, ...next.filter(p => !seen.has(p.id))];
}

export function appendPage(data: PhotoFeed, next: PhotoFeed) {
  return {...data, sense:next.sense ?? data.sense, next_cursor:next.next_cursor, items:appendPhotos(data.items,next.items)};
}

// Keep the exact request (also when it has no cursor). One retry at a time until the view changes.
export async function readPhotoPage(read: () => Promise<PhotoFeed>, signal: AbortSignal, starting: () => void) {
  for (;;) {
    signal.throwIfAborted();
    const page = await read();
    signal.throwIfAborted();
    if (page.sense?.state !== "starting") return page;
    starting();
    await new Promise<void>(resolve => {
      const done = () => { clearTimeout(timer); signal.removeEventListener("abort", done); resolve(); };
      const timer = setTimeout(done, 600);
      signal.addEventListener("abort", done, {once:true});
    });
  }
}

export async function restorePhotoFeed(
  read: (cursor: string | null) => Promise<PhotoFeed>, target: number | ((first: PhotoFeed) => number),
  publish: (data: PhotoFeed, complete: boolean) => void, current: () => boolean,
) {
  if (!current()) return;
  let data = await read(null);
  while (current()) {
    // Asked after every page: what she opens or picks while the rest is being read has to stay, too.
    const complete = !data.next_cursor || data.items.length >= (typeof target === "number" ? target : target(data));
    publish(data, complete);
    if (complete || !current()) return;
    const next = await read(data.next_cursor);
    if (!current()) return;
    if (!next.items.length || next.next_cursor === data.next_cursor) {
      publish({...data, next_cursor:null, sense:next.sense ?? data.sense}, true);
      return;
    }
    data = appendPage(data, next);
  }
}
