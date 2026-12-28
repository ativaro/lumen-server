import assert from "node:assert/strict";
import { guestLink, invitationLink, invitationToken } from "../src/invitation-link.ts";

const token = "aB_-".repeat(10) + "123";
const url = new URL(invitationLink("https://lumen.example", token));
Object.defineProperty(globalThis, "location", {value: {origin: "https://page.invalid"}});
assert.equal(invitationLink(undefined, token), "https://page.invalid/#invite=" + token);
assert.equal(guestLink("test"), "https://page.invalid/gast#test");
assert.equal(guestLink("test", "https://main.invalid"), "https://main.invalid/gast#test");
assert.equal(url.pathname, "/");
assert.equal(url.search, "");
assert.equal(invitationToken(url.hash), token);
assert.equal(invitationToken(`#invite=${token}&invite=${token}`), "");
for (const hash of ["", "#main-content", "#invite=short", "#invite=%ZZ", "#invite=" + "a".repeat(44)]) {
  assert.equal(invitationToken(hash), "");
}
assert.throws(() => invitationLink("https://lumen.example", token + "&other=x"));
console.log("Invitation link: fragment roundtrip, duplicate/invalid token rejection passed");
