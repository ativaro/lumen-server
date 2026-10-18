import assert from "node:assert/strict";
import { wrappingKey, wrapperKey, enroll, unlockPasskey } from "../src/vault-passkey.ts";
const secret = crypto.getRandomValues(new Uint8Array(32)),
  salt = crypto.getRandomValues(new Uint8Array(32)),
  iv = crypto.getRandomValues(new Uint8Array(12));
const context = "https://synthetic.invalid:account-a:personal";
const key = await wrappingKey(secret.buffer, salt.buffer, context);
assert.equal(key.extractable, false);
const encrypted = await crypto.subtle.encrypt(
  { name: "AES-GCM", iv, additionalData: new TextEncoder().encode(context) },
  key,
  new TextEncoder().encode("synthetic credential hash"),
);
const again = await wrappingKey(secret.buffer, salt.buffer, context);
assert.equal(
  new TextDecoder().decode(
    await crypto.subtle.decrypt(
      {
        name: "AES-GCM",
        iv,
        additionalData: new TextEncoder().encode(context),
      },
      again,
      encrypted,
    ),
  ),
  "synthetic credential hash",
);
for (const c of ["other-account", "other-vault", "other-origin"]) {
  const wrong = await wrappingKey(secret.buffer, salt.buffer, c);
  await assert.rejects(
    crypto.subtle.decrypt(
      {
        name: "AES-GCM",
        iv,
        additionalData: new TextEncoder().encode(context),
      },
      wrong,
      encrypted,
    ),
  );
}
new Uint8Array(encrypted)[0] ^= 1;
await assert.rejects(
  crypto.subtle.decrypt(
    { name: "AES-GCM", iv, additionalData: new TextEncoder().encode(context) },
    key,
    encrypted,
  ),
);
await assert.rejects(wrappingKey(new ArrayBuffer(0), salt.buffer, context));
console.log(
  "Passkey envelope: authenticated encryption, account/vault/origin binding, nonextractable wrapping key, tamper rejection passed",
);

// WebAuthn is synthetic here; these tests do not certify an authenticator or browser.
const stored = new Map<string, string>();
Object.assign(globalThis, {
  location: new URL("https://synthetic.invalid"),
  localStorage: {
    getItem: (k: string) => stored.get(k) ?? null,
    setItem: (k: string, v: string) => stored.set(k, v),
    removeItem: (k: string) => stored.delete(k),
  },
});
const deviceSecret = crypto.getRandomValues(new Uint8Array(32));
const credentialId = crypto.getRandomValues(new Uint8Array(32)).buffer;
let flags = 5, prfEnabled = true, cancelEnrollment: AbortController | undefined;
Object.defineProperty(globalThis, "navigator", { configurable: true, value: {
  credentials: {
    create: async (options: any) => {
      assert.equal(options.publicKey.authenticatorSelection.userVerification, "required");
      assert.equal(options.publicKey.rp.id, "synthetic.invalid");
      return { rawId: credentialId, getClientExtensionResults: () => ({ prf: { enabled: prfEnabled } }) };
    },
    get: async (options: any) => {
      assert.equal(options.publicKey.userVerification, "required");
      assert.equal(options.publicKey.rpId, "synthetic.invalid");
      assert.deepEqual(options.publicKey.allowCredentials[0].id, credentialId);
      if (options.signal?.aborted) throw new DOMException("Aborted", "AbortError");
      const authData = new Uint8Array(37); authData[32] = flags;
      cancelEnrollment?.abort();
      return { response: { authenticatorData: authData.buffer },
        getClientExtensionResults: () => ({ prf: { results: { first: deviceSecret.slice().buffer } } }) };
    },
  },
} });
const account = "synthetic-account", scope = "personal";
const contextKey = wrapperKey(account, scope);
assert.equal(contextKey, "lumen.vault.passkey.v1:https://synthetic.invalid:synthetic-account:personal");
const bundle = { password: btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))), keyFile: "" };
await enroll(contextKey, account, bundle);
const saved = stored.get(contextKey)!;
assert(!saved.includes(bundle.password));
assert.deepEqual(await unlockPasskey(contextKey), bundle);
for (const missing of [wrapperKey("other-account", scope), wrapperKey(account, "other-vault")])
  await assert.rejects(unlockPasskey(missing));
for (const f of [0, 1, 4]) {
  flags = f;
  await assert.rejects(unlockPasskey(contextKey));
}
flags = 5;
const altered = JSON.parse(saved);
const encryptedBytes = Uint8Array.from(atob(altered.ciphertext), c => c.charCodeAt(0));
encryptedBytes[0] ^= 1;
altered.ciphertext = btoa(String.fromCharCode(...encryptedBytes));
stored.set(contextKey, JSON.stringify(altered));
await assert.rejects(unlockPasskey(contextKey));
stored.set(contextKey, saved);
const aborted = new AbortController(); aborted.abort();
await assert.rejects(unlockPasskey(contextKey, aborted.signal));
prfEnabled = false;
await assert.rejects(enroll("unsupported", account, bundle));
assert(!stored.has("unsupported"));
prfEnabled = true;
cancelEnrollment = new AbortController();
await assert.rejects(enroll("cancelled", account, bundle, cancelEnrollment.signal));
assert(!stored.has("cancelled"));
console.log("Synthetic WebAuthn flow: required verification, context, missing flags, tamper, unsupported PRF and cancelled enrollment passed");
