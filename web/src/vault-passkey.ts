import type { CredentialBundle } from "./vault-crypto";
const encode = (a: ArrayBuffer) =>
  btoa(String.fromCharCode(...new Uint8Array(a)));
const decode = (s: string) =>
  Uint8Array.from(atob(s), (c) => c.charCodeAt(0)).buffer;
const bytes = (s: string) => new TextEncoder().encode(s);
export const wrapperKey = (user: string, vault: string) =>
  `lumen.vault.passkey.v1:${location.origin}:${user}:${vault}`;
export type Wrapper = {
  version: 1;
  credential: string;
  salt: string;
  iv: string;
  ciphertext: string;
};
export async function wrappingKey(
  prf: ArrayBuffer,
  salt: ArrayBuffer,
  context: string,
) {
  if (prf.byteLength !== 32)
    throw Error("Passkey unterstützt keine sichere Tresorentsperrung.");
  const source = await crypto.subtle.importKey("raw", prf, "HKDF", false, [
    "deriveKey",
  ]);
  return crypto.subtle.deriveKey(
    { name: "HKDF", hash: "SHA-256", salt, info: bytes(context) },
    source,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt", "decrypt"],
  );
}
async function assertion(
  id: ArrayBuffer,
  salt: ArrayBuffer,
  signal?: AbortSignal,
) {
  const credential = (await navigator.credentials.get({
    signal,
    publicKey: {
      challenge: crypto.getRandomValues(new Uint8Array(32)),
      rpId: location.hostname,
      allowCredentials: [{ type: "public-key", id }],
      userVerification: "required",
      timeout: 60000,
      extensions: {
        prf: { eval: { first: salt } },
      } as AuthenticationExtensionsClientInputs,
    },
  })) as PublicKeyCredential | null;
  const result = credential?.getClientExtensionResults() as {
    prf?: { results?: { first: ArrayBuffer } };
  };
  if (!credential || !result?.prf?.results?.first)
    throw Error(
      "Dieser Passkey unterstützt keine Tresorentsperrung. Bitte das Masterpasswort verwenden.",
    );
  const authData = new Uint8Array(
    (credential.response as AuthenticatorAssertionResponse).authenticatorData,
  );
  if (authData.length < 37 || !(authData[32] & 4) || !(authData[32] & 1))
    throw Error("Die Gerätebestätigung fehlt.");
  return result.prf.results.first;
}
export async function enroll(
  context: string,
  user: string,
  bundle: CredentialBundle,
  signal?: AbortSignal,
  displayName = "Lumen Vault",
) {
  const salt = crypto.getRandomValues(new Uint8Array(32)).buffer;
  const credential = (await navigator.credentials.create({
    signal,
    publicKey: {
      challenge: crypto.getRandomValues(new Uint8Array(32)),
      rp: { id: location.hostname, name: displayName },
      user: {
        id: bytes(user),
        name: displayName,
        displayName,
      },
      pubKeyCredParams: [
        { type: "public-key", alg: -7 },
        { type: "public-key", alg: -257 },
      ],
      authenticatorSelection: {
        residentKey: "preferred",
        userVerification: "required",
      },
      attestation: "none",
      timeout: 60000,
      extensions: { prf: {} } as AuthenticationExtensionsClientInputs,
    },
  })) as PublicKeyCredential | null;
  if (
    !credential ||
    !(credential.getClientExtensionResults() as { prf?: { enabled?: boolean } })
      .prf?.enabled
  )
    throw Error(
      "Dieser Passkey unterstützt keine Tresorentsperrung. Bitte das Masterpasswort verwenden.",
    );
  const secret = await assertion(credential.rawId, salt, signal);
  try {
    const key = await wrappingKey(secret, salt, context),
      iv = crypto.getRandomValues(new Uint8Array(12));
    const plain = bytes(JSON.stringify(bundle));
    try {
      const ciphertext = await crypto.subtle.encrypt(
        { name: "AES-GCM", iv, additionalData: bytes(context) },
        key,
        plain,
      );
      if (signal?.aborted) throw Error("Abgebrochen.");
      localStorage.setItem(
        context,
        JSON.stringify({
          version: 1,
          credential: encode(credential.rawId),
          salt: encode(salt),
          iv: encode(iv.buffer),
          ciphertext: encode(ciphertext),
        } satisfies Wrapper),
      );
    } finally {
      plain.fill(0);
    }
  } finally {
    new Uint8Array(secret).fill(0);
  }
}
export async function unlockPasskey(
  context: string,
  signal?: AbortSignal,
): Promise<CredentialBundle> {
  const saved = localStorage.getItem(context);
  if (!saved || saved.length > 8192)
    throw Error("Kein Passkey für diesen Tresor eingerichtet.");
  const w: Wrapper = JSON.parse(saved);
  if (w.version !== 1) throw Error("Passkey bitte neu einrichten.");
  const salt = decode(w.salt),
    secret = await assertion(decode(w.credential), salt, signal);
  try {
    const key = await wrappingKey(secret, salt, context);
    const plain = await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: decode(w.iv), additionalData: bytes(context) },
      key,
      decode(w.ciphertext),
    );
    try {
      const bundle = JSON.parse(new TextDecoder().decode(plain));
      if (
        typeof bundle.password !== "string" ||
        typeof bundle.keyFile !== "string"
      )
        throw Error("Passkey bitte neu einrichten.");
      return bundle;
    } finally {
      new Uint8Array(plain).fill(0);
    }
  } finally {
    new Uint8Array(secret).fill(0);
  }
}
