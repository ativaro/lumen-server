import { createSHA256 } from "hash-wasm";
import { accountSignal, checkAccount, person } from "./account-request";
import { api, csrf, refusal } from "./api";
import { tr } from "./i18n";

type State = {id: string; offset: number; size: number; space_checked?:boolean};
const chunkSize = 4 * 1024 ** 2;

/** The server forgets the session. While the part that was stopped is still being written it answers 409 (busy):
 *  then it is asked again a few times. Gone already (404) is as good as forgotten. */
async function letGo(session: string, lifetime: AbortSignal) {
  for (let turn = 0; turn < 6; turn++) {
    try { await api(`/drive/uploads/${session}`, undefined, "DELETE", lifetime); return true; }
    catch (error) {
      const status = (error as {status?: number}).status;
      if (status === 404) return true;
      if (status !== 409) return false;
      await new Promise(done => setTimeout(done, 300));
    }
  }
  return false;
}

/** One part of a file. Not with `fetch`: only XMLHttpRequest says how much of it has left the device. */
function putPart(url: string, part: Blob, sent: (bytes: number) => void, signal?: AbortSignal) {
  return new Promise<State>((done, fail) => {
    const request = new XMLHttpRequest(), stop = () => request.abort();
    signal?.throwIfAborted();
    request.open("PUT", url);
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.setRequestHeader("X-Lumen-CSRF", csrf);
    if (person) request.setRequestHeader("X-Lumen-Account", person);
    request.upload.onprogress = event => sent(event.loaded);
    request.onload = () => {
      checkAccount(request.status);
      if (signal?.aborted) return fail(signal.reason);
      let answer: State & {detail?: string} | undefined;
      try { answer = JSON.parse(request.responseText); } catch { /* a gateway in the server's place */ }
      if (answer && request.status >= 200 && request.status < 300) done(answer);
      else fail(refusal(request.status, answer?.detail ? answer : {detail: "Übertragung unterbrochen. Dieselbe Datei erneut auswählen, um fortzusetzen."}, !!answer?.detail));
    };
    // A TypeError, as `api` throws it: no answer, the part may have arrived.
    request.onerror = request.onabort = () => fail(signal?.aborted ? signal.reason : new TypeError(tr("Keine Verbindung zum Server. Bitte prüfe deine Netzwerkverbindung.")));
    signal?.addEventListener("abort", stop, {once: true});
    request.onloadend = () => signal?.removeEventListener("abort", stop);
    request.send(part);
  });
}

/** Transfers that ask whether their file is there already: the same bytes go one after the other, so that of two
 *  like files in one go the second is told. */
const asking = new Map<string, Promise<void>>();

/** `signal` calls the upload off: what the server holds of it is let go (it is not left to be gone on with), and
 *  nothing is finished. Once the last part is there and the file is being finished, it is no more called off.
 *  `numbered`: where the name is taken the file goes in with a number to it, "plan (2).txt", instead of being refused.
 *  `unlessThere` (Photos): where the photo library holds these bytes already, nothing goes over and `null` comes back. */
export async function uploadDrive<T>(file: File, account: string, folder: string | null,
  previous: {id: string; revision: number} | undefined, progress: (done: number, total: number) => void,
  signal?: AbortSignal, numbered?: true, unlessThere?: true, delivery?: {id:string; ready:()=>void}): Promise<T> {
  const lifetime = accountSignal(null, account);
  signal = accountSignal(signal, account);
  signal.throwIfAborted();
  const hash = await createSHA256(); hash.init();
  for (let offset = 0; offset < file.size; offset += chunkSize) {
    signal?.throwIfAborted();
    hash.update(new Uint8Array(await file.slice(offset, offset + chunkSize).arrayBuffer()));
    progress(0, file.size);
  }
  const sha256 = hash.digest("hex");
  // Stable per intended destination/version: reselecting the same file resumes it.
  const keyHash = await createSHA256();
  keyHash.init(); keyHash.update(JSON.stringify([account, folder, file.name, file.size, sha256, previous?.id, previous?.revision, file.type, ...numbered ? ["numbered"] : [], ...delivery ? [delivery.id,file.webkitRelativePath] : []]));
  const hex = keyHash.digest("hex").slice(0, 32);
  signal.throwIfAborted();
  const pendingKey = "lumen-drive-upload:" + hex;
  // A reselected part, even after its temporary ZIP is gone, belongs to the same receipt.
  let requestId = delivery ? [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join("-") : localStorage.getItem(pendingKey);
  if (!requestId) { requestId = crypto.randomUUID(); localStorage.setItem(pendingKey, requestId); }

  let free = () => {};
  if (unlessThere) {
    while (asking.has(sha256)) await asking.get(sha256);
    asking.set(sha256, new Promise<void>(done => free = () => { asking.delete(sha256); done(); }));
  }
  try {
    let state: State, session: string | undefined;
    try {
      state = await api<State>("/drive/uploads/" + requestId, {
        folder, name: file.name, size: file.size, sha256,
        mime: /^[\w.+-]+\/[\w.+-]+$/.test(file.type) ? file.type : "application/octet-stream",
        replaces: previous?.id ?? null, revision: previous?.revision ?? null, numbered, unless_there: unlessThere, import_id: delivery?.id,
        import_path: delivery && file.webkitRelativePath || undefined,
      }, undefined, signal);
      if ("existing" in state) { localStorage.removeItem(pendingKey); return null as T; }
      if (delivery) {
        if (!state.space_checked) throw new Error(tr("Ungültiger Übertragungsstand."));
        delivery.ready();
      }
      session = state.id;
      // All of it only once the server has said so: until then it can still be called off.
      const told = (bytes: number) => progress(Math.min(bytes, Math.floor(file.size * .99)), file.size);
      while (state.offset < file.size) {
        const from = state.offset, end = Math.min(from + chunkSize, file.size);
        told(from);
        signal?.throwIfAborted();
        state = await putPart(`/api/drive/uploads/${state.id}?offset=${from}`,
          file.slice(from, end), sent => told(from + sent), signal);
        if (state.offset !== end) throw new Error(tr("Ungültiger Übertragungsstand."));
      }
      signal?.throwIfAborted();
    } catch (error) {
      // Called off: the part that is there is of no use to anyone. Without an answer from the server it stays, and the
      // same file goes on from it.
      if (!delivery && signal.aborted && !lifetime.aborted && session && await letGo(session, lifetime)) localStorage.removeItem(pendingKey);
      throw error;
    }
    progress(file.size, file.size);
    // The server reads and writes the whole file before it answers: the usual time, and a second more for each MB.
    const saved = await api<T>(`/drive/uploads/${state.id}/finish`, {}, undefined, lifetime, {wait: 30000 + Math.floor(file.size / 1000)});
    localStorage.removeItem(pendingKey);
    return saved;
  } finally { free(); }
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

type Place = {id: string | null; fresh: boolean};
export type KnownFolder = {id: string; name: string; parent_id: string | null; trashed?: boolean; shared_with_me?: boolean};

/** Where the files of a tree go, below `base`: a folder of `known` is used again, a missing one is made once, and one
 *  made elsewhere meanwhile is taken. A forbidden one (403) fails its files without asking again; after any other
 *  refusal the next file asks anew. */
export function folderPlaces(base: string | null, known: KnownFolder[]) {
  const places = new Map<string, Promise<Place>>();
  const place = (names: string[]): Promise<Place> => {
    if (!names.length) return Promise.resolve({id: base, fresh: false});
    const key = names.join("/");
    let found = places.get(key);
    if (!found) {
      found = place(names.slice(0, -1)).then(async parent => {
        const name = names[names.length - 1].trim();
        const among = () => known.find(f => !f.trashed && f.name === name && (f.parent_id ?? null) === parent.id && (parent.id !== null || !f.shared_with_me));
        const old = parent.fresh ? undefined : among();
        if (old) return {id: old.id, fresh: false};
        try { return {id: (await api<{id: string}>("/file-folders", {name, parent_id: parent.id})).id, fresh: true}; }
        catch (error) {
          if ((error as {status?: number}).status !== 409) throw error;
          // The name is taken: another window or device made it since the list was read.
          known = await api<KnownFolder[]>("/file-folders");
          const made = among();
          if (!made) throw error;
          return {id: made.id, fresh: false};
        }
      });
      places.set(key, found);
      found.catch(error => { if (error.status !== 403) places.delete(key); });
    }
    return found;
  };
  return place;
}
