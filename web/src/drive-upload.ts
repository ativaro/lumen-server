import { createSHA256 } from "hash-wasm";
import { api, csrf } from "./api";
import { tr } from "./i18n";

type State = {id: string; offset: number; size: number};
const chunkSize = 4 * 1024 ** 2;

export async function uploadDrive<T>(file: File, workspace: string, folder: string | null,
  previous: {id: string; revision: number} | undefined, progress: (done: number, total: number) => void): Promise<T> {
  const hash = await createSHA256(); hash.init();
  for (let offset = 0; offset < file.size; offset += chunkSize) {
    hash.update(new Uint8Array(await file.slice(offset, offset + chunkSize).arrayBuffer()));
    progress(0, file.size);
  }
  const sha256 = hash.digest("hex");
  // Stable per intended destination/version: reselecting the same file resumes it.
  const keyHash = await createSHA256();
  keyHash.init(); keyHash.update(JSON.stringify([workspace, folder, file.name, file.size, sha256, previous?.id, previous?.revision, file.type]));
  const hex = keyHash.digest("hex").slice(0, 32);
  const pendingKey = "lumen-drive-upload:" + hex;
  let requestId = localStorage.getItem(pendingKey);
  if (!requestId) { requestId = crypto.randomUUID(); localStorage.setItem(pendingKey, requestId); }

  let state = await api<State>("/drive/uploads/" + requestId, {
    workspace, folder, name: file.name, size: file.size, sha256,
    mime: /^[\w.+-]+\/[\w.+-]+$/.test(file.type) ? file.type : "application/octet-stream",
    replaces: previous?.id ?? null, revision: previous?.revision ?? null,
  });
  while (state.offset < file.size) {
    progress(state.offset, file.size);
    const end = Math.min(state.offset + chunkSize, file.size);
    const response = await fetch(`/api/drive/uploads/${state.id}?offset=${state.offset}`, {
      method: "PUT", headers: {"Content-Type": "application/octet-stream", "X-Lumen-CSRF": csrf},
      body: file.slice(state.offset, end),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || tr("Übertragung unterbrochen. Dieselbe Datei erneut auswählen, um fortzusetzen."));
    if (result.offset !== end) throw new Error(tr("Ungültiger Übertragungsstand."));
    state = result;
  }
  progress(file.size, file.size);
  const saved = await api<T>(`/drive/uploads/${state.id}/finish`, {});
  localStorage.removeItem(pendingKey);
  return saved;
}
