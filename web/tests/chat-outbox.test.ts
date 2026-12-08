// node --experimental-strip-types tests/chat-outbox.test.ts
import assert from "node:assert/strict";
import { createOutbox, type Outgoing } from "../src/chat-outbox.ts";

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
console.log("Chat outbox: order, failure, sending again, discarding, a second account, no connection and a reload passed.");
