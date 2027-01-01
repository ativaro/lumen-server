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
const link = crypto.randomUUID();
first.put(id, { Title: "Private <test>", LumenChatLink: "private imported field" });
assert.equal(first.list()[0].chatLink, undefined);
first.put(id, { Title: "Private <test>", LumenChatLink: link });
assert.equal(first.list()[0].chatLink, link);
assert(!JSON.stringify(first.catalogue()).includes(link));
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
{
  const v=new VaultSession(); await v.create(password,"Consent fixture");
  const token=v.put(null,{Title:"Example API",LumenType:"token",URL:"https://service.example/api?private=hidden",UserName:"private-id",Password:"synthetic-consent-secret",Notes:"private-note"});
  const rows=v.catalogue();
  assert.deepEqual(rows,[{id:token,title:"Example API",kind:"token",origin:"https://service.example"}]);
  for(const hidden of ["private-id","synthetic-consent-secret","private-note","hidden"])
    assert(!JSON.stringify(rows).includes(hidden));
  assert.throws(()=>v.actionCredentials(token,"https://other.example"));
  assert.equal(v.actionCredentials(token,"https://service.example").token_secret,"synthetic-consent-secret");
  v.put(token,{Title:"Example API",LumenHidden:"1"});
  assert.equal(v.get(token).fields.LumenHidden,"1");
  assert.deepEqual(v.catalogue(),[]);
  assert.throws(()=>v.actionCredentials(token,"https://service.example"));
  const synced=new VaultSession();await synced.open(await v.save(),password);
  assert.deepEqual(synced.catalogue(),[]);
  synced.put(token,{Title:"Renamed while hidden"});
  assert.deepEqual(synced.catalogue(),[]);
  v.put(token,{Title:"Example API",LumenHidden:"0"});
  assert.equal(v.catalogue().length,1);
  v.flag(token,"LumenTrash",true);
  assert.deepEqual(v.catalogue(),[]);
  assert.throws(()=>v.actionCredentials(token,"https://service.example"));
}
{
  const v=new VaultSession(); await v.create(password,"Generic HTTP fixture");
  const id=v.put(null,{Title:"Synthetic login",LumenType:"login",URL:"http://service.example:8123/path?hidden=private",UserName:"private-user",Password:"local-only-password"});
  assert.deepEqual(v.catalogue(),[{id,title:"Synthetic login",kind:"login",origin:"http://service.example:8123"}]);
  assert.throws(()=>v.actionCredentials(id,"http://service.example:8123"));
  assert.deepEqual(v.httpCredentials(id,"http://service.example:8123"),{origin:"http://service.example:8123",auth:"login",username:"private-user",password:"local-only-password"});
  assert.throws(()=>v.httpCredentials(id,"http://other.example:8123"));
  v.put(id,{Title:"Synthetic login",URL:"http://user:password@service.example"});
  assert.equal(v.catalogue()[0].origin,"");
  assert.throws(()=>v.httpCredentials(id,"http://service.example"));
  v.put(id,{Title:"Synthetic login",URL:"https://service.example",LumenHidden:"1"});
  assert.throws(()=>v.httpCredentials(id,"https://service.example"));
}
{
  const v=new VaultSession(); await v.create(password,"MCP Bearer fixture");
  const fields={Title:"Synthetic MCP",LumenType:"token",URL:"https://mcp.example/private/endpoint?key=hidden",Password:"synthetic-mcp-secret"};
  const id=v.put(null,fields);
  assert.deepEqual(v.mcpCredentials(id,"https://mcp.example",""),{origin:"https://mcp.example",url:fields.URL,token_secret:fields.Password});
  assert.equal(v.mcpCredentials(id,"https://mcp.example","/mcp?transport=http").url,"https://mcp.example/mcp?transport=http");
  v.put(id,{Title:fields.Title,LumenApiBase:"https://mcp.example/other",LumenApiAuth:"bearer"});
  assert.equal(v.mcpCredentials(id,"https://mcp.example","").url,"https://mcp.example/other");
  for(const bad of ["http://mcp.example","https://other.example","https://mcp.example/","https://user@mcp.example","https://mcp.example#fragment"])
    assert.throws(()=>v.mcpCredentials(id,bad,""));
  for(const path of ["//other.example/mcp","https://other.example/mcp","mcp","/mcp#fragment","/\\\\other.example","/mcp\nnext"])
    assert.throws(()=>v.mcpCredentials(id,"https://mcp.example",path));
  for(const update of [
    {LumenType:"login"},{LumenHidden:"1"},{LumenConflict:"1"},{LumenTrash:"1"},
    {LumenApiAuth:"header"},{LumenApiAuth:"token_pair"},{LumenApiTokenId:"pair-id"},{UserName:"pair-id"},
    {Password:""},{LumenApiBase:"http://mcp.example/mcp"},{LumenApiBase:"https://user:secret@mcp.example/mcp"},
    {LumenApiBase:"https://mcp.example/mcp#fragment"},{LumenApiBase:"https://mcp.example/m\ncp"},
  ]) {
    const candidate=v.put(null,{...fields,...update});
    assert.throws(()=>v.mcpCredentials(candidate,"https://mcp.example",""),JSON.stringify(Object.keys(update)));
  }
  assert(!JSON.stringify(v.catalogue()).includes(fields.Password));
  assert(!JSON.stringify(v.catalogue()).includes("private/endpoint"));
  assert(!JSON.stringify(v.catalogue()).includes("key=hidden"));
  console.log("MCP Bearer release: exact visible token, HTTPS origin/path, pair exclusion and redacted catalogue passed");
}

// Deleting for good: only what lies in the bin, and no older copy brings it back.
{
  const owner = new VaultSession();
  await owner.create(password, "Purge");
  const gone = owner.put(null, { Title: "Gone name", Password: "gone-secret" }),
    kept = owner.put(null, { Title: "Kept", Password: "kept-secret" });
  assert.throws(() => owner.purge([gone]));
  owner.flag(gone, "LumenTrash", true);
  assert.throws(() => owner.purge([gone, kept]));
  assert.throws(() => owner.purge([]));
  const before = await owner.save();
  owner.accept();
  const open = async (bytes: ArrayBuffer) => {
    const session = new VaultSession();
    await session.open(bytes, password);
    return session;
  };
  const stale = await open(before);
  owner.purge([gone]);
  const after = await owner.save();
  owner.accept();
  const ids = (session: VaultSession) => session.list().map((e) => e.id);
  assert.deepEqual(ids(await open(after)), [kept]);
  // An older copy merged into the new one, and the new one into an older copy.
  const reopened = await open(after);
  assert.equal(await reopened.merge(before), 0);
  assert.deepEqual(ids(reopened), [kept]);
  assert.equal(await stale.merge(after), 0);
  assert.deepEqual(ids(stale), [kept]);
  // An older copy that still changed the entry in its bin brings nothing back either.
  const late = await open(before);
  late.flag(gone, "LumenFavorite", true);
  assert.equal(await late.merge(after), 0);
  assert.deepEqual(ids(late), [kept]);
  assert.deepEqual(ids(await open(await late.save())), [kept]);
  // Restored or changed elsewhere before this deletion was published: it stays.
  for (const change of [
    (s: VaultSession) => s.flag(gone, "LumenTrash", false),
    (s: VaultSession) => s.put(gone, { Title: "Gone name", Password: "newer-secret" }),
  ]) {
    const here = await open(before),
      there = await open(before);
    here.purge([gone]);
    change(there);
    await here.merge(await there.save());
    assert.deepEqual(new Set(ids(here)), new Set([gone, kept]));
  }
  // The other client's recycle group, with an attachment: both leave the file.
  const native = await open(before);
  const db = native.db!;
  db.createRecycleBin();
  const entry = db.createEntry(db.getDefaultGroup());
  entry.fields.set("Title", "Attached");
  const binary = await db.createBinary(new TextEncoder().encode("attached-bytes").buffer);
  entry.binaries.set("a.txt", binary);
  db.remove(entry);
  assert.equal(native.list().find((e) => e.id === entry.uuid.id)?.trash, true);
  native.purge([entry.uuid.id]);
  const clean = await open(await native.save());
  assert(!ids(clean).includes(entry.uuid.id));
  assert.equal(clean.db!.binaries.getAll().length, 0);
}
