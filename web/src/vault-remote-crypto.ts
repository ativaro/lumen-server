import type { CredentialBundle } from "./vault-crypto";

export type RemoteUnlockRequest = {
  id: string; user_id: string; version_id: string; public_key: string;
  state: string; expires: string; verification_code: string; requester_label: string; nonce: string;
};
const encode = (value: ArrayBuffer) => btoa(String.fromCharCode(...new Uint8Array(value)));
const decode = (value: string) => Uint8Array.from(atob(value), c => c.charCodeAt(0));
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export function remoteLabel(request: Pick<RemoteUnlockRequest, "id" | "user_id" | "version_id" | "public_key" | "nonce">, user: string) {
  if (request.user_id !== user || ![request.id, user, request.version_id].every(v => uuid.test(v)) ||
      request.public_key.length > 1024 || !/^[A-Za-z0-9_-]{43}$/.test(request.nonce)) throw Error("Ungültige Tresoranfrage.");
  return new TextEncoder().encode(JSON.stringify([
    "lumen-vault-remote-v1", request.id, user, request.version_id, request.public_key, request.nonce,
  ]));
}
export async function remoteCode(request: Parameters<typeof remoteLabel>[0], user: string) {
  const hash = await crypto.subtle.digest("SHA-256", remoteLabel(request, user));
  return String(new DataView(hash).getUint32(0) % 1000000).padStart(6, "0");
}
function credential(value: unknown): CredentialBundle {
  const bundle = value as CredentialBundle | null;
  const hash = (v: unknown): v is string => typeof v === "string" && (v === "" || /^[A-Za-z0-9+/]{43}=$/.test(v));
  if (!bundle || !hash(bundle.password) || !hash(bundle.keyFile) || !(bundle.password || bundle.keyFile))
    throw Error("Ungültiger Tresorschlüssel.");
  return {password: bundle.password, keyFile: bundle.keyFile};
}
export async function sealRemoteUnlock(request: RemoteUnlockRequest, user: string, bundle: CredentialBundle) {
  const label = remoteLabel(request, user);
  if (request.state !== "pending" || !Number.isFinite(Date.parse(request.expires)) || Date.parse(request.expires) <= Date.now() ||
      request.verification_code !== await remoteCode(request, user)) throw Error("Tresoranfrage abgelaufen oder verändert.");
  const key = await crypto.subtle.importKey("spki", decode(request.public_key), {name: "RSA-OAEP", hash: "SHA-256"}, false, ["encrypt"]);
  const algorithm = key.algorithm as RsaHashedKeyAlgorithm;
  if (algorithm.modulusLength !== 3072 || [...algorithm.publicExponent].join(",") !== "1,0,1")
    throw Error("Ungültiger Empfängerschlüssel.");
  const plain = new TextEncoder().encode(JSON.stringify(credential(bundle)));
  try { return encode(await crypto.subtle.encrypt({name: "RSA-OAEP", label}, key, plain)); }
  finally { plain.fill(0); }
}
export async function newRemoteUnlock(user: string, version: string) {
  const pair = await crypto.subtle.generateKey({name: "RSA-OAEP", modulusLength: 3072,
    publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256"}, false, ["encrypt", "decrypt"]);
  let privateKey: CryptoKey | null = pair.privateKey;
  const request = {id: crypto.randomUUID(), user_id: user, version_id: version,
    public_key: encode(await crypto.subtle.exportKey("spki", pair.publicKey))};
  return {
    request,
    close() { privateKey = null; },
    async open(ciphertext: string, approved: RemoteUnlockRequest) {
      const key = privateKey; privateKey = null;
      if (!key || ciphertext.length !== 512) throw Error("Tresoranfrage bereits beendet.");
      if (Object.entries(request).some(([name, value]) => approved[name as keyof typeof request] !== value))
        throw Error("Tresoranfrage verändert.");
      const plain = await crypto.subtle.decrypt({name: "RSA-OAEP", label: remoteLabel(approved, user)}, key, decode(ciphertext));
      try { return credential(JSON.parse(new TextDecoder().decode(plain))); }
      finally { new Uint8Array(plain).fill(0); }
    },
  };
}
