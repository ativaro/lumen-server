import assert from "node:assert/strict";
import { invitationLink, invitationToken } from "../src/invitation-link.ts";

const token = "aB_-".repeat(10) + "123";
const url = new URL(invitationLink("https://lumen.example", token));
assert.equal(url.pathname, "/");
assert.equal(url.search, "");
assert.equal(invitationToken(url.hash), token);
assert.equal(invitationToken(`#invite=${token}&invite=${token}`), "");
for (const hash of ["", "#main-content", "#invite=short", "#invite=%ZZ", "#invite=" + "a".repeat(44)]) {
  assert.equal(invitationToken(hash), "");
}
assert.throws(() => invitationLink("https://lumen.example", token + "&other=x"));
console.log("Invitation link: fragment roundtrip, duplicate/invalid token rejection passed");
