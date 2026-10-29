const MAX_BYTES = 32 * 1024 * 1024;
const MAX_ENTRIES = 256;

// Protected previews live only in the mounted view, never in persistent browser storage.
export class PhotoThumbnailCache {
  private images = new Map<string, Blob>();
  private requests = new Set<AbortController>();
  private bytes = 0;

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
      const response = await fetch(source, { signal: request.signal, credentials: "same-origin", cache: "no-store" });
      if (!response.ok) throw Object.assign(new Error("Photo preview unavailable"), { status: response.status });
      const image = await response.blob();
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
    this.images.clear();
    this.bytes = 0;
  }
}
