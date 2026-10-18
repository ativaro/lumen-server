import type { CredentialBundle } from "./vault-crypto";

type Host = { postMessage: (message: unknown) => Promise<unknown> };
function host(): Host | undefined {
  return (window as unknown as { webkit?: { messageHandlers?: { lumenVaultUnlock?: Host } } })
    .webkit?.messageHandlers?.lumenVaultUnlock;
}
export function hasDeviceUnlock(scope: string): boolean {
  return scope === "personal" && !!host();
}
export async function deviceUnlock(
  user: string, scope: string, operation: "status" | "save" | "load" | "remove",
  signal: AbortSignal, bundle?: CredentialBundle,
): Promise<unknown> {
  if (signal.aborted || !hasDeviceUnlock(scope)) throw Error("Geräteentsperrung nicht verfügbar.");
  const result = await host()!.postMessage({ user, scope, operation, ...(bundle ? { bundle } : {}) });
  if (signal.aborted) throw Error("Abgebrochen.");
  return result;
}
export function deviceCredential(value: unknown): CredentialBundle {
  if (!value || typeof value !== "object") throw Error("Ungültiger Tresorschlüssel.");
  const { password, keyFile } = value as CredentialBundle;
  const hash = (v: unknown): v is string => typeof v === "string" &&
    (v === "" || (v.length === 44 && /^[A-Za-z0-9+/]{43}=$/.test(v)));
  if (!hash(password) || !hash(keyFile) || !(password || keyFile)) throw Error("Ungültiger Tresorschlüssel.");
  return { password, keyFile };
}
