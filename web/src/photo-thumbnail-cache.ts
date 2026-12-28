import { accountFetch } from "./account-request.ts";
const MAX_BYTES = 32 * 1024 * 1024;
const MAX_ENTRIES = 256;
type Pending = { source: string; id: string; signal: AbortSignal; resolve: (image: Blob) => void; reject: (error: unknown) => void };
const failure = (status: number) => Object.assign(new Error("Photo preview unavailable"), { status });

// Protected previews live only in the mounted view, never in persistent browser storage.
export class PhotoThumbnailCache {
  private images = new Map<string, Blob>();
  private requests = new Set<AbortController>();
  private bytes = 0;
  private queued: Pending[] = [];
  private scheduled = false;
  private active = 0;

  private async single(source: string, signal: AbortSignal) {
    const response = await accountFetch(source, { signal, credentials: "same-origin", cache: "no-store" });
    if (!response.ok) throw failure(response.status);
    return response.blob();
  }

  private fetchImage(source: string, signal: AbortSignal): Promise<Blob> {
    const id = /^\/api\/photos\/([0-9a-f-]{36})\/thumbnail(?:\?|$)/i.exec(source)?.[1]?.toLowerCase();
    if (!id) return this.single(source, signal);
    return new Promise((resolve, reject) => {
      const aborted = () => reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
      const finish = (fn: () => void) => { signal.removeEventListener("abort", aborted); fn(); };
      signal.addEventListener("abort", aborted, { once: true });
      this.queued.push({ source, id, signal,
        resolve: image => finish(() => resolve(image)), reject: error => finish(() => reject(error)) });
      if (!this.scheduled) {
        this.scheduled = true;
        queueMicrotask(() => { this.scheduled = false; this.flush(); });
      }
    });
  }

  private flush() {
    while (this.active < 2 && this.queued.length) {
      const entries = this.queued.splice(0, 32).filter(entry => !entry.signal.aborted);
      if (!entries.length) continue;
      this.active++;
      void this.batch(entries).finally(() => { this.active--; this.flush(); });
    }
  }

  private async batch(entries: Pending[]) {
    const controller = new AbortController();
    this.requests.add(controller);
    const cancelIfUnused = () => { if (entries.every(entry => entry.signal.aborted)) controller.abort(); };
    for (const entry of entries) entry.signal.addEventListener("abort", cancelIfUnused);
    const waiting = new Map<string, Pending[]>();
    for (const entry of entries) waiting.set(entry.id, [...(waiting.get(entry.id) ?? []), entry]);
    const fallback = async (items: Pending[]) => Promise.all(items.map(async entry => {
      try { entry.resolve(await this.single(entry.source, entry.signal)); } catch (error) { entry.reject(error); }
    }));
    try {
      const query = new URLSearchParams();
      for (const id of waiting.keys()) query.append("ids", id);
      const response = await accountFetch("/api/photos/thumbnails?" + query, {
        signal: controller.signal, credentials: "same-origin", cache: "no-store",
      });
      if ([404, 413, 429].includes(response.status)) { await response.body?.cancel(); await fallback(entries); return; }
      if (!response.ok) throw failure(response.status);
      const form = await response.formData();
      controller.signal.throwIfAborted();
      const raw = form.get("__errors");
      if (form.getAll("__errors").length > 1 || (raw !== null && typeof raw !== "string")) throw new Error("Invalid photo errors");
      const errors = raw === null ? {} : JSON.parse(raw as string);
      if (!errors || typeof errors !== "object" || Array.isArray(errors)) throw new Error("Invalid photo errors");
      for (const [id, status] of Object.entries(errors)) {
        if ((id !== "*" && !waiting.has(id)) || typeof status !== "number" || status < 400 || status > 599) throw new Error("Invalid photo errors");
        if (id === "*" || [401, 403].includes(status)) throw failure(status);
      }
      for (const key of form.keys()) if (key !== "__errors" && !waiting.has(key)) throw new Error("Unexpected photo part");
      for (const [id, items] of waiting) {
        if (errors[id]) continue;
        const image = form.get(id);
        if (form.getAll(id).length !== 1 || !(image instanceof Blob) || image.size > 2 * 1024 * 1024 ||
            !["image/jpeg", "image/png", "image/webp", "image/gif"].includes(image.type)) throw new Error("Invalid photo part");
      }
      // Validate every part before resolving any image from this batch.
      for (const [id, items] of waiting) {
        if (errors[id] === 413) await fallback(items);
        else if (errors[id]) for (const item of items) item.reject(failure(errors[id]));
        else for (const item of items) item.resolve(form.get(id) as Blob);
      }
    } catch (error) {
      for (const items of waiting.values()) for (const item of items) item.reject(error);
    } finally {
      this.requests.delete(controller);
      for (const entry of entries) entry.signal.removeEventListener("abort", cancelIfUnused);
    }
  }

  read(source: string) {
    const image = this.images.get(source);
    if (image) {
      this.images.delete(source);
      this.images.set(source, image);
    }
    return image;
  }

  async load(source: string, signal: AbortSignal) {
    signal.throwIfAborted();
    const cached = this.read(source);
    if (cached) return cached;
    const request = new AbortController();
    const abort = () => request.abort();
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) request.abort();
    this.requests.add(request);
    try {
      const image = await this.fetchImage(source, request.signal);
      request.signal.throwIfAborted();
      if (!image.type.startsWith("image/")) throw new Error("Invalid photo preview");
      if (image.size <= MAX_BYTES) {
        const previous = this.images.get(source);
        this.bytes += image.size - (previous?.size ?? 0);
        this.images.delete(source);
        this.images.set(source, image);
        while (this.bytes > MAX_BYTES || this.images.size > MAX_ENTRIES) {
          const oldest = this.images.keys().next().value!;
          this.bytes -= this.images.get(oldest)!.size;
          this.images.delete(oldest);
        }
      }
      return image;
    } finally {
      signal.removeEventListener("abort", abort);
      this.requests.delete(request);
    }
  }

  remove(source: string) {
    const image = this.images.get(source);
    if (image) this.bytes -= image.size;
    this.images.delete(source);
  }

  clear() {
    for (const request of this.requests) request.abort();
    this.requests.clear();
    this.queued = [];
    this.images.clear();
    this.bytes = 0;
  }
}
