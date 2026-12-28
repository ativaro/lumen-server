import { accountFetch } from "./account-request.ts";
import { csrf } from "./api";
import { tr } from "./i18n";
export type Version = {
  id: string;
  parent: string | null;
  current: boolean;
  sha256: string;
  created: string;
  size: number;
};
export class VaultWorker {
  private worker = new Worker(new URL("./vault-worker.ts", import.meta.url), {
    type: "module",
  });
  private next = 0;
  private closed = false;
  private pending = new Map<
    number,
    {
      resolve: (value: any) => void;
      reject: (error: Error) => void;
      timer: ReturnType<typeof setTimeout>;
    }
  >();
  constructor() {
    this.worker.onmessage = ({ data }) => {
      const p = this.pending.get(data.id);
      if (!p) return;
      clearTimeout(p.timer);
      this.pending.delete(data.id);
      data.error ? p.reject(new Error(tr(data.error))) : p.resolve(data.result);
    };
    this.worker.onerror = () => this.close();
  }
  call<T = any>(method: string, ...args: unknown[]): Promise<T> {
    if (this.closed) return Promise.reject(new Error(tr("Tresor gesperrt.")));
    return new Promise((resolve, reject) => {
      const id = ++this.next;
      const timer = setTimeout(() => this.close(), 30000);
      this.pending.set(id, { resolve, reject, timer });
      this.worker.postMessage({ id, method, args });
    });
  }
  close() {
    this.closed = true;
    this.worker.terminate();
    for (const p of this.pending.values()) {
      clearTimeout(p.timer);
      p.reject(new Error(tr("Tresor gesperrt oder Zeitlimit erreicht.")));
    }
    this.pending.clear();
  }
}
export async function vaultFetch(
  path: string,
  body?: ArrayBuffer,
  method?: string,
) {
  const response = await accountFetch("/api/vault/" + path, {
    method: method || (body ? "POST" : "GET"),
    cache: "no-store",
    headers: {
      "X-Lumen-CSRF": csrf,
      ...(body ? { "Content-Type": "application/octet-stream" } : {}),
    },
    body,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(tr(error.detail || "Tresor konnte nicht geladen werden."));
  }
  return response;
}
export async function versionBytes(scope: string, version: Version) {
  const bytes = await (
    await vaultFetch(`${scope}/versions/${version.id}/content`)
  ).arrayBuffer();
  const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))]
    .map((v) => v.toString(16).padStart(2, "0"))
    .join("");
  if (hash !== version.sha256)
    throw Error(tr("Die Tresorfassung ist beschädigt."));
  return bytes;
}
