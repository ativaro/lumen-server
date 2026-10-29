import assert from "node:assert/strict";
import { PhotoThumbnailCache } from "../src/photo-thumbnail-cache.ts";

const original = globalThis.fetch, signal = () => new AbortController().signal;
let requests = 0, response = () => new Response(new Blob(["preview"], { type: "image/webp" }));
globalThis.fetch = async (_url, options) => {
  requests++;
  assert.equal(options?.cache, "no-store");
  assert.equal(options?.credentials, "same-origin");
  return response();
};
try {
  const cache = new PhotoThumbnailCache();
  const first = await cache.load("/1?v=1", signal());
  assert.equal(await cache.load("/1?v=1", signal()), first);
  assert.equal(requests, 1, "Scrolling back reuses the completed preview");
  await cache.load("/1?v=2", signal());
  assert.equal(requests, 2, "A newly processed version is fetched again");
  const otherAccount = new PhotoThumbnailCache();
  await otherAccount.load("/1?v=1", signal());
  assert.equal(requests, 3, "Caches never cross gallery/account instances");
  cache.remove("/1?v=2");
  assert.equal(cache.read("/1?v=2"), undefined, "A failed decode can evict only that image");
  assert.equal(cache.read("/1?v=1"), first);
  cache.clear();
  await cache.load("/1?v=1", signal());
  assert.equal(requests, 4, "Access invalidation discards completed previews");

  for (let i = 0; i < 256; i++) await cache.load("/item/" + i, signal());
  assert.equal(cache.read("/1?v=1"), undefined, "Entry count is bounded");
  cache.read("/item/0");
  await cache.load("/item/256", signal());
  assert(cache.read("/item/0"));
  assert.equal(cache.read("/item/1"), undefined, "Least recently used entries are evicted first");

  response = () => new Response(new Blob([new Uint8Array(1024 * 1024)], { type: "image/jpeg" }));
  cache.clear();
  for (let i = 0; i < 33; i++) await cache.load("/large/" + i, signal());
  assert.equal(cache.read("/large/0"), undefined, "Retained image bytes are bounded at 32 MiB");
  assert(cache.read("/large/1"));

  for (const status of [401, 403, 404, 503]) {
    response = () => new Response("denied", { status });
    await assert.rejects(cache.load("/failure", signal()), { status });
    assert.equal(cache.read("/failure"), undefined, "Errors are never cached");
  }
  response = () => new Response("login page", { headers: { "Content-Type": "text/html" } });
  await assert.rejects(cache.load("/html", signal()), /Invalid photo preview/);
  assert.equal(cache.read("/html"), undefined);

  let finish!: (response: Response) => void, active: AbortSignal | undefined;
  globalThis.fetch = async (_url, options) => {
    active = options?.signal ?? undefined;
    return new Promise<Response>(resolve => { finish = resolve; });
  };
  for (const reason of ["clear", "unmount"]) {
    const controller = new AbortController();
    const pending = cache.load("/delayed", controller.signal);
    if (reason === "clear") cache.clear(); else controller.abort();
    assert(active?.aborted);
    finish(new Response(new Blob(["old account"], { type: "image/webp" })));
    await assert.rejects(pending, { name: "AbortError" });
    assert.equal(cache.read("/delayed"), undefined, "Late responses cannot refill a cleared cache");
  }
  console.log("PASS: reuse, versions, account isolation, access invalidation, LRU/byte limits, errors and stale cancellation");
} finally {
  globalThis.fetch = original;
}
