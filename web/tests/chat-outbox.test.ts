// node --experimental-strip-types tests/chat-outbox.test.ts
import assert from "node:assert/strict";
import { back, createOutbox, leave, chatStore, read, write as keep, type Outgoing } from "../src/chat-outbox.ts";

const calls: string[] = [];
let answer: (seq: number | Error) => void = () => undefined;
const box = createOutbox<Outgoing>(
  entry => {
    calls.push(entry.key);
    return new Promise((resolve, reject) => { answer = value => value instanceof Error ? reject(value) : resolve(value); });
  },
  async error => ({ error: (error as Error).message }),
);
const settle = () => new Promise(resolve => setTimeout(resolve));
const state = () => box.all().map(row => [row.key, row.seq ?? row.error ?? "unterwegs"]);
const add = (key: string, chat: string, owner = "ich") => box.add({ key, owner, chat });

add("a", "1");
add("b", "1");
add("c", "1");
await settle();
assert.deepEqual(calls, ["a"], "one after the other");
assert.deepEqual(state(), [["a", "unterwegs"], ["b", "unterwegs"], ["c", "unterwegs"]]);
box.drop(row => row.key === "c");
answer(new Error("weg"));
await settle();
assert.deepEqual(calls, ["a"], "what did not go holds back what was written after it");
add("d", "1");
await settle();
assert.deepEqual(state(), [["a", "weg"], ["b", "unterwegs"], ["d", "unterwegs"]]);
box.again("b", {});
await settle();
assert.deepEqual(calls, ["a"], "only what failed can be sent again");
box.again("a", {});
answer(1);
await settle();
answer(2);
await settle();
assert.deepEqual(calls, ["a", "a", "b", "d"], "again with the same key, then the rest in the order written");
answer(new Error("nein"));
await settle();
add("e", "1");
add("f", "2");
await settle();
assert.deepEqual(calls.slice(4), ["f"], "another chat does not wait");
answer(1);
box.drop(row => row.key === "d");
await settle();
assert.deepEqual(calls.slice(4), ["f", "e"], "discarding lets the next one go, and what was discarded never");
answer(3);
await settle();
assert.deepEqual(state(), [["a", 1], ["b", 2], ["e", 3], ["f", 1]]);
add("g", "1");
await settle();
answer(new Error("weg"));
await settle();
add("h", "1", "du");
await settle();
assert.equal(calls.at(-1), "h", "another account in this tab does not wait behind what it cannot see");
box.add({ key: "i", owner: "du", chat: "1", lane: "i" });
await settle();
assert.equal(calls.at(-1), "i", "a line of its own waits behind nothing");
box.add({ key: "j", owner: "du", chat: "1" });
answer(new Error("weg"));
await settle();
assert.equal(calls.at(-1), "i", "and what waits in the chat still waits for its own");

// Without a connection nothing is refused: the entry waits, goes by itself, and what follows keeps its place. The
// device holds exactly what has not left.
const sent: string[] = [], device = new Map<string, string>();
let down = true, wake: () => void = () => undefined;
type Row = Outgoing & { text: string };
const offline = createOutbox<Row>(
  async entry => { if (down) throw new TypeError("weg"); sent.push(entry.text); return sent.length; },
  async error => ({ error: (error as Error).message }),
  { is: error => error instanceof TypeError, wait: () => new Promise<void>(done => { wake = done; }) },
  {
    put: entry => device.set(entry.key, entry.text),
    delete: key => device.delete(key),
    // What a page that is gone left behind; "a" is here already and does not come twice.
    left: async owner => owner === "ich" ? [{ key: "a", owner, chat: "1", text: "doppelt" }, { key: "z", owner, chat: "9", text: "von früher", held: true }] : [],
  },
);
const write = (key: string, text: string) => offline.add({ key, owner: "ich", chat: "1", text });
write("a", "eins");
write("b", "zwei");
write("c", "weg damit");
await settle();
assert.deepEqual(offline.all().map(row => [row.key, row.held, row.error]), [["a", true, undefined], ["b", undefined, undefined], ["c", undefined, undefined]]);
assert.deepEqual([...device.keys()], ["a", "b", "c"], "kept on the device while it waits");
wake();
await settle();
assert.equal(offline.all()[0].held, true, "still no connection: it waits on");
offline.patch("a", { text: "eins, geändert" });
offline.drop(row => row.key === "c");
assert.deepEqual([...device], [["a", "eins, geändert"], ["b", "zwei"]], "changed words are kept, discarded ones are not");
down = false;
assert.deepEqual(sent, [], "nothing before the wait is over");
wake();
await settle();
assert.deepEqual(sent, ["eins, geändert", "zwei"], "by itself, once each, in order");
assert.deepEqual([...device], [], "what has left is no longer kept");
await offline.restore("du");
await offline.restore("ich");
await settle();
assert.deepEqual(sent.slice(2), ["von früher"], "what a gone page left goes, what this one has already does not");
assert.deepEqual([...device], []);

// A quick second message cannot overtake the first one while storage is opening, even with concurrent readers.
for (const failed of [false, true]) {
  const order: string[] = [];
  let resume!: (rows: Outgoing[]) => void;
  const loaded = new Promise<Outgoing[]>(done => { resume = done; });
  const next = createOutbox<Outgoing>(async row => { order.push(row.key); return order.length; }, async () => ({}),
    undefined, { put: () => {}, delete: () => {}, left: () => loaded });
  const restoring = [next.restore("ich"), next.restore("ich")];
  next.add({ owner: "ich", chat: "chat", key: "second" });
  await settle();
  assert.deepEqual(order, [], "nothing sent until restoration");
  resume([{ owner: "ich", chat: "chat", key: "first", error: failed ? "failed" : undefined }]);
  await Promise.all(restoring);
  await settle();
  assert.deepEqual(order, failed ? [] : ["first", "second"]);
  if (failed) next.again("first", {});
  await settle();
  assert.deepEqual(order, ["first", "second"]);
}

// Discarding the first waiting message frees its place immediately, even while offline.
down = true;
write("d", "nicht mehr");
await settle();
const oldWake = wake;
offline.drop(row => row.key === "d");
write("e", "bleibt");
await settle();
assert.equal(offline.all().at(-1)?.held, true, "the next entry can be changed or discarded while offline");
oldWake();
await settle();
assert.equal(offline.all().at(-1)?.held, true);
down = false;
wake();
await settle();
assert.deepEqual(sent.slice(3), ["bleibt"]);

// Where the server says why, its sentence stays at the entry while it waits; a try without one keeps none of it.
let why: string | true = "Speicherziel nicht erreichbar.";
const told = createOutbox<Outgoing>(async () => { throw new Error("503"); }, async () => ({ error: "abgewiesen" }),
  { is: () => why, wait: () => new Promise<void>(done => { wake = done; }) });
told.add({ key: "w", owner: "ich", chat: "1" });
await settle();
assert.deepEqual([told.all()[0].held, told.all()[0].error], ["Speicherziel nicht erreichbar.", undefined]);
why = true;
wake();
await settle();
assert.equal(told.all()[0].held, true, "the older sentence is gone");

// What is typed and picked stays under its account and chat; "Abmelden" takes all of one account and no other's, and
// nothing of it is written afterwards, until that account is back.
const stored = new Map<string, string>([["lumen:andere", "bleibt"]]);
globalThis.localStorage = {
  get length() { return stored.size; }, key: (index: number) => [...stored.keys()][index] ?? null,
  getItem: (key: string) => stored.get(key) ?? null, setItem: (key: string, value: string) => { stored.set(key, value); },
  removeItem: (key: string) => { stored.delete(key); },
} as Storage;
keep("draft", "ich", "1", "Bis morgen");
keep("with", "ich", "1", { links: [{ kind: "note", id: "n" }] });
keep("alone", "ich", "", { "1": true });
keep("draft", "du", "1", "{kein JSON");
assert.equal(read("draft", "ich", "1"), "Bis morgen");
assert.deepEqual(read("with", "ich", "1"), { links: [{ kind: "note", id: "n" }] });
assert.equal(read("draft", "du", "1"), "{kein JSON", "words are kept as they are");
keep("draft", "ich", "1", "");
assert.equal(read("draft", "ich", "1"), null, "no words, nothing kept");
keep("draft", "ich", "1", "Doch noch");
leave("ich");
assert.deepEqual([...stored.keys()].sort(), ["lumen:andere", "lumen:chat-draft:du:1"]);
keep("draft", "ich", "1", "zu spät");
await chatStore().put("ich", "1", { name: "zu spät" });
assert.equal(read("draft", "ich", "1"), null, "a page still open writes nothing back");
back("ich");
keep("draft", "ich", "1", "wieder da");
assert.equal(read("draft", "ich", "1"), "wieder da");

// The app around the page (the window of Lumen Desktop, the iPhone app) keeps one text per account over a restart: the
// words and what refers to them, and what has not left, never a file. Each `import` of the module with its own query is
// a fresh start of the page: it knows nothing but what the app gives back.
const app = { text: "", gives: 0, takes: 0 };
globalThis.lumenKept = { get: async () => { app.gives++; return app.text; }, set: (text: string) => { app.takes++; app.text = text; } };
const later = () => new Promise(resolve => setTimeout(resolve, 450));
type Written = Outgoing & { created: string; text: string; attached: { name: string } | null; gone?: boolean; error?: string };
const plain = (entry: Written): Written => entry.attached ? { ...entry, attached: null, gone: true, error: "Datei ist nach dem Neustart weg" } : entry;
const entry = (key: string, attached: Written["attached"] = null): Written => ({ key, owner: "ich", chat: "1", created: "2026-12-20T10:00:0" + key.slice(-1) + "Z", text: "Text " + key, attached });
stored.clear();

const first = await import("../src/chat-outbox.ts?first");
first.write("draft", "ich", "1", "Schreibt vor dem Lesen");
await later();
assert.equal(app.takes, 0, "nothing goes to the app before the page has read what it kept");
assert.equal(await first.takeFromApp(), null, "the app holds nothing yet");
assert.equal(first.read("draft", "ich", "1"), "Schreibt vor dem Lesen", "the page's own storage is as before");
first.write("draft", "ich", "1", "Bis morgen");
first.write("with", "ich", "1", { links: [{ kind: "note", id: "n" }], reply: { id: "m1", sender: "du" } });
first.write("alone", "ich", "", { "1": false });
first.write("panel", "ich", "1", "Frage an Lumen");
first.write("unsaved", "ich", "", [{ key: "u1", chat: "1" }]);
const store = first.deviceStore<Written>("lumen-test-first", plain);
await store.put(entry("k1"));
await store.put(entry("k2", { name: "geheim.pdf" }));
await later();
const copy = JSON.parse(app.text);
assert.equal(copy.owner, "ich");
assert.deepEqual(Object.keys(copy.local).sort(), ["lumen:chat-alone:ich:", "lumen:chat-draft:ich:1", "lumen:chat-panel:ich:1", "lumen:chat-unsaved:ich:", "lumen:chat-with:ich:1"],
  "the words, what goes with them, the question to Lumen, the changes that did not save and the mode of the chat");
assert.deepEqual(copy.unsent.map((row: Written) => row.key), ["k1", "k2"], "what has not left");
assert.ok(!app.text.includes("geheim.pdf"), "no file, not even its name, goes to the app");
assert.deepEqual(copy.unsent[1], { ...entry("k2"), attached: null, gone: true, error: "Datei ist nach dem Neustart weg" }, "an entry that had a file comes back refused, its words stay");

// A start without anything in the page: the app gives back what was kept, and only that account's.
stored.clear();
const second = await import("../src/chat-outbox.ts?second");
const taken = await second.takeFromApp();
assert.equal(taken?.owner, "ich");
assert.equal(second.appKeeps(), true, "the app offers the store and the page has read it");
assert.equal(second.read("draft", "ich", "1"), "Bis morgen");
assert.deepEqual(second.read("with", "ich", "1"), { links: [{ kind: "note", id: "n" }], reply: { id: "m1", sender: "du" } });
assert.deepEqual(second.read("alone", "ich", ""), { "1": false });
assert.equal(second.read("panel", "ich", "1"), "Frage an Lumen");
const again = second.deviceStore<Written>("lumen-test-second", plain);
assert.deepEqual((await again.left("ich")).map(row => row.key), ["k1", "k2"], "the outbox takes them up like those of a page that is gone");
assert.deepEqual(await again.left("ich"), [], "once");
second.write("draft", "ich", "1", "Bis morgen, noch ein Satz");
await later();
assert.deepEqual(JSON.parse(app.text).unsent.map((row: Written) => row.key), ["k1", "k2"], "what was taken up is kept on until it has left");
assert.equal(JSON.parse(app.text).local["lumen:chat-draft:ich:1"], "Bis morgen, noch ein Satz");

// Sent, discarded, emptied: the app's text goes. It is one text; nothing else of it stays.
await again.delete("k1");
await again.delete("k2");
second.write("draft", "ich", "1", "");
second.write("with", "ich", "1", null);
second.write("alone", "ich", "", null);
second.write("panel", "ich", "1", "");
second.write("unsaved", "ich", "", null);
await later();
assert.equal(app.text, "", "nothing kept, no text");

// "Abmelden" takes it at once and nothing is written afterwards.
second.write("draft", "ich", "1", "Wieder etwas");
await later();
assert.notEqual(app.text, "");
second.leave("ich");
assert.equal(app.text, "", "at once");
second.write("draft", "ich", "1", "zu spät");
await later();
assert.equal(app.text, "");

// Not the other account's: the text names its account, the page takes up the words of that one only.
app.text = JSON.stringify({ v: 1, owner: "du", local: { "lumen:chat-draft:ich:1": "fremd", "lumen:chat-draft:du:1": "mein" },
  unsent: [{ key: "z", owner: "ich", chat: "1" }, { key: "w", owner: "du", chat: "1" }] });
stored.clear();
const third = await import("../src/chat-outbox.ts?third");
const mine = await third.takeFromApp();
assert.deepEqual([mine?.owner, mine?.unsent.map(row => row.key)], ["du", ["w"]]);
assert.deepEqual([...stored.keys()], ["lumen:chat-draft:du:1"]);
app.text = "{kein JSON";
assert.equal(await (await import("../src/chat-outbox.ts?fourth")).takeFromApp(), null, "a text that is none is nothing");

// An app that cannot read what it kept says so, it does not answer "nothing": the page writes nothing over it, asks before
// closing as without a store, and the sign-out still takes the text away.
globalThis.lumenKept = { get: async () => { throw new Error("not read"); }, set: (text: string) => { app.takes++; app.text = text; } };
app.takes = 0; app.text = "Das Wichtige"; stored.clear();
const sixth = await import("../src/chat-outbox.ts?sixth");
assert.equal(await sixth.takeFromApp(), null);
assert.equal(sixth.appKeeps(), false, "nothing is promised");
sixth.write("draft", "ich", "1", "Wörter");
await later();
assert.deepEqual([app.takes, app.text], [0, "Das Wichtige"], "what the app kept is not written over");
sixth.leave("ich");
assert.equal(app.text, "", "signing out takes it away all the same");

// An app that did not keep what the page gave it says so (`set` answers `false` or is refused): until a write goes through,
// the page promises nothing and asks before closing as without a store.
let reply: () => unknown = () => false;
globalThis.lumenKept = { get: async () => "", set: () => reply() };
stored.clear();
const seventh = await import("../src/chat-outbox.ts?seventh");
assert.equal(await seventh.takeFromApp(), null);
assert.equal(seventh.appKeeps(), true, "an app that answers nothing is believed");
seventh.write("draft", "ich", "1", "Eins");
await later();
assert.equal(seventh.appKeeps(), false, "false: not kept");
reply = () => Promise.resolve(true);
seventh.write("draft", "ich", "1", "Zwei");
await later();
assert.equal(seventh.appKeeps(), true, "kept again");
reply = () => Promise.reject(new Error("refused"));
seventh.write("draft", "ich", "1", "Drei");
await later();
assert.equal(seventh.appKeeps(), false, "refused: not kept");
reply = () => { throw new Error("no handler"); };
seventh.write("draft", "ich", "1", "Vier");
await later();
assert.equal(seventh.appKeeps(), false, "an app that fails at once: not kept");

// An app without the store (a browser, a window of an older Lumen Desktop): everything as before.
delete (globalThis as { lumenKept?: unknown }).lumenKept;
stored.clear();
const fifth = await import("../src/chat-outbox.ts?fifth");
assert.equal(fifth.appKeeps(), false);
assert.equal(await fifth.takeFromApp(), null);
fifth.write("draft", "ich", "1", "Nur im Browser");
assert.equal(fifth.read("draft", "ich", "1"), "Nur im Browser");
fifth.leave("ich");
assert.equal(fifth.read("draft", "ich", "1"), null);

console.log("Chat outbox: order, failure, sending again, discarding, a second account, no connection, a reload, signing out and the app's copy over a restart passed.");
