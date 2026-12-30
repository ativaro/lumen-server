import type { Photo } from "./photos";

export type PhotoFeed = {
  months?: {month:string; count:number}[];
  previous_cursor?: string | null;
  items: Photo[]; next_cursor: string | null; processor_ready: boolean };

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
      publish(data, true);
      return;
    }
    data = { ...data, next_cursor: next.next_cursor, items: [...data.items, ...next.items] };
  }
}
