import { createSHA256 } from "hash-wasm";
import { api, csrf } from "./api";
import { tr } from "./i18n";

type State = {id: string; offset: number; size: number};
const chunkSize = 4 * 1024 ** 2;

/** The server forgets the session. While the part that was stopped is still being written it answers 409 (busy):
 *  then it is asked again a few times. Gone already (404) is as good as forgotten. */
async function letGo(session: string) {
  for (let turn = 0; turn < 6; turn++) {
    try { await api(`/drive/uploads/${session}`, undefined, "DELETE"); return true; }
    catch (error) {
      const status = (error as {status?: number}).status;
      if (status === 404) return true;
      if (status !== 409) return false;
      await new Promise(done => setTimeout(done, 300));
    }
  }
  return false;
}

/** `signal` calls the upload off: what the server holds of it is let go (it is not left to be gone on with), and
 *  nothing is finished. Once the last part is there and the file is being finished, it is no more called off. */
export async function uploadDrive<T>(file: File, account: string, folder: string | null,
  previous: {id: string; revision: number} | undefined, progress: (done: number, total: number) => void,
  signal?: AbortSignal): Promise<T> {
  const hash = await createSHA256(); hash.init();
  for (let offset = 0; offset < file.size; offset += chunkSize) {
    signal?.throwIfAborted();
    hash.update(new Uint8Array(await file.slice(offset, offset + chunkSize).arrayBuffer()));
    progress(0, file.size);
  }
  const sha256 = hash.digest("hex");
  // Stable per intended destination/version: reselecting the same file resumes it.
  const keyHash = await createSHA256();
  keyHash.init(); keyHash.update(JSON.stringify([account, folder, file.name, file.size, sha256, previous?.id, previous?.revision, file.type]));
  const hex = keyHash.digest("hex").slice(0, 32);
  const pendingKey = "lumen-drive-upload:" + hex;
  let requestId = localStorage.getItem(pendingKey);
  if (!requestId) { requestId = crypto.randomUUID(); localStorage.setItem(pendingKey, requestId); }

  let state: State, session: string | undefined;
  try {
    state = await api<State>("/drive/uploads/" + requestId, {
      folder, name: file.name, size: file.size, sha256,
      mime: /^[\w.+-]+\/[\w.+-]+$/.test(file.type) ? file.type : "application/octet-stream",
      replaces: previous?.id ?? null, revision: previous?.revision ?? null,
    }, undefined, signal);
    session = state.id;
    while (state.offset < file.size) {
      progress(state.offset, file.size);
      const end = Math.min(state.offset + chunkSize, file.size);
      const response = await fetch(`/api/drive/uploads/${state.id}?offset=${state.offset}`, {
        method: "PUT", headers: {"Content-Type": "application/octet-stream", "X-Lumen-CSRF": csrf},
        body: file.slice(state.offset, end), signal,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(tr(result.detail || "Übertragung unterbrochen. Dieselbe Datei erneut auswählen, um fortzusetzen."));
      if (result.offset !== end) throw new Error(tr("Ungültiger Übertragungsstand."));
      state = result;
    }
    signal?.throwIfAborted();
  } catch (error) {
    // Called off: the part that is there is of no use to anyone. Without an answer from the server it stays, and the
    // same file goes on from it.
    if (signal?.aborted && session && await letGo(session)) localStorage.removeItem(pendingKey);
    throw error;
  }
  progress(file.size, file.size);
  const saved = await api<T>(`/drive/uploads/${state.id}/finish`, {});
  localStorage.removeItem(pendingKey);
  return saved;
}

/** One file of a chosen folder, with the folder names leading to it (the chosen folder first). */
export type TreeFile = {file: File; folders: string[]};

export const pickedTree = (files: FileList): TreeFile[] =>
  [...files].map(file => ({file, folders: file.webkitRelativePath.split("/").slice(0, -1)}));

/** Entries must be taken from the drop event synchronously; the browser drops them after the handler returns. */
export async function droppedTree(entries: FileSystemEntry[]): Promise<TreeFile[]> {
  const found: TreeFile[] = [];
  async function walk(entry: FileSystemEntry, folders: string[]) {
    if (entry.isFile) {
      found.push({file: await new Promise<File>((ok, fail) => (entry as FileSystemFileEntry).file(ok, fail)), folders});
      return;
    }
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    for (;;) { // readEntries answers in batches; an empty batch ends the directory
      const batch = await new Promise<FileSystemEntry[]>((ok, fail) => reader.readEntries(ok, fail));
      if (!batch.length) return;
      for (const child of batch) await walk(child, [...folders, entry.name]);
    }
  }
  for (const entry of entries) await walk(entry, []);
  return found;
}
