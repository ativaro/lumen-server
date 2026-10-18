import assert from "node:assert/strict";
import { deviceUnlock, deviceCredential, hasDeviceUnlock } from "../src/vault-device-unlock.ts";
const w = {} as any;
(globalThis as any).window = w;
assert.equal(hasDeviceUnlock("personal"), false);
const hash = btoa(String.fromCharCode(...new Uint8Array(32)));
for (const value of [null, {}, {password: "plaintext", keyFile: ""}, {password: "", keyFile: ""}, {password: hash, keyFile: 2}]) {
  assert.throws(() => deviceCredential(value));
}
assert.deepEqual(deviceCredential({password: hash, keyFile: ""}), {password: hash, keyFile: ""});
let calls = 0;
const controller = new AbortController();
w.webkit = { messageHandlers: { lumenVaultUnlock: { postMessage: async (message: any) => {
  calls++; assert.equal(message.scope, "personal"); return { available: true, enrolled: false };
} } } };
assert.equal(hasDeviceUnlock("personal"), true);
assert.equal(hasDeviceUnlock("other-vault"), false);
await assert.rejects(deviceUnlock("user", "other-vault", "load", controller.signal));
assert.equal(calls, 0);
assert.deepEqual(await deviceUnlock("user", "personal", "status", controller.signal), { available: true, enrolled: false });
controller.abort();
await assert.rejects(deviceUnlock("user", "personal", "load", controller.signal));
assert.equal(calls, 1);
const pending = new AbortController();
w.webkit.messageHandlers.lumenVaultUnlock.postMessage = async () => { pending.abort(); return {password: hash, keyFile: ""}; };
await assert.rejects(deviceUnlock("user", "personal", "load", pending.signal));
console.log("Device unlock: missing host, malformed material, scope isolation, cancelled replies passed");
