import { VaultSession } from "./vault-crypto";
const session = new VaultSession();
const methods = [
  "open",
  "create",
  "list",
  "catalogue",
  "actionCredentials",
  "httpCredentials",
  "get",
  "field",
  "put",
  "flag",
  "merge",
  "save",
  "accept",
  "credentials",
  "openCredential",
  "rekey",
] as const;
let queue = Promise.resolve();
self.onmessage = (event) => {
  queue = queue.then(() => handle(event));
};
const handle = async ({ data: { id, method, args } }: MessageEvent) => {
  try {
    if (!methods.includes(method)) throw Error("Ungültige Aktion.");
    const result = await (
      session[method as (typeof methods)[number]] as (...args: any[]) => any
    ).apply(session, args);
    self.postMessage(
      { id, result },
      result instanceof ArrayBuffer ? { transfer: [result] } : {},
    );
  } catch {
    self.postMessage({
      id,
      error:
        "Tresor konnte nicht verarbeitet werden. Passphrase, Datei und unterstützte KDBX4-Parameter prüfen.",
    });
  }
};
