import assert from "node:assert/strict";
import { VaultSession } from "../src/vault-crypto.ts";
const password = "synthetic vault test passphrase";
const first = new VaultSession();
await first.create(password, "Synthetic");
const id = first.put(null, {
  Title: "Private <test>",
  Password: "synthetic-secret",
  LumenType: "login",
});
const encrypted = await first.save();
assert(!Buffer.from(encrypted).includes(Buffer.from("synthetic-secret")));
const left = new VaultSession(),
  right = new VaultSession();
await left.open(encrypted, password);
await right.open(encrypted, password);
left.put(id, { Title: "Left", Password: "left-secret" });
right.put(id, { Title: "Right", Password: "right-secret" });
assert.equal(await left.merge(await right.save()), 1);
const rows = left.list();
assert.equal(rows.length, 2);
assert(rows.some((e) => e.conflict));
assert.deepEqual(
  new Set(rows.map((e) => left.get(e.id, true).fields.Password)),
  new Set(["left-secret", "right-secret"]),
);
const merged = await left.save(),
  reopened = new VaultSession();
await reopened.openCredential(merged, await left.credentials());
assert.equal(reopened.list().length, 2);
await assert.rejects(new VaultSession().open(encrypted, "wrong"));
await assert.rejects(left.rekey(password));
await left.rekey("replacement synthetic passphrase");
const rotated = await left.save();
await assert.rejects(new VaultSession().open(rotated, password));
await new VaultSession().open(rotated, "replacement synthetic passphrase");
console.log(
  "KDBX encrypted roundtrip, wrong password, conflict preservation, credential wrap payload and rekey passed",
);
const different = new VaultSession();
await different.create(password, "Other vault");
await assert.rejects(first.merge(await different.save()));
const header = new Uint8Array(await first.save());
let pos = 12;
while (header[pos] !== 0)
  pos += 5 + new DataView(header.buffer).getUint32(pos + 1, true);
assert.deepEqual([...header.slice(pos + 5, pos + 9)], [13, 10, 13, 10]);
const unchanged = new VaultSession();
await unchanged.open(encrypted, password);
const deletion = new VaultSession();
await deletion.open(encrypted, password);
{
  const e = [...deletion.db!.getDefaultGroup().allEntries()][0];
  deletion.db!.move(e, null);
  unchanged.put(id, { Title: "Keep concurrent edit", Password: "keep-me" });
  assert.equal(await unchanged.merge(await deletion.save()), 1);
  assert(
    unchanged
      .list()
      .some((e) => unchanged.get(e.id, true).fields.Password === "keep-me"),
  );
}

assert(!JSON.stringify(first.get(id)).includes("synthetic-secret"));
assert.equal(first.field(id, "Password"), "synthetic-secret");
