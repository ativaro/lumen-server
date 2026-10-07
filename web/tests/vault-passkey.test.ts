import assert from "node:assert/strict";
import { wrappingKey } from "../src/vault-passkey.ts";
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
