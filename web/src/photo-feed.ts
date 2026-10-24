import type { Photo } from "./photos";

export type PhotoFeed = { items: Photo[]; next_cursor: string | null; processor_ready: boolean };

export async function restorePhotoFeed(
  read: (cursor: string | null) => Promise<PhotoFeed>, target: number,
  publish: (data: PhotoFeed, complete: boolean) => void, current: () => boolean,
) {
  if (!current()) return;
  let data = await read(null);
  while (current()) {
    const complete = !data.next_cursor || data.items.length >= target;
    publish(data, complete);
    if (complete || !current()) return;
    const next = await read(data.next_cursor);
    if (!current()) return;
    if (!next.items.length || next.next_cursor === data.next_cursor) {
      publish(data, true);
      return;
    }
    data = { ...next, items: [...data.items, ...next.items] };
  }
}
