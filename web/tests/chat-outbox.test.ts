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
console.log("Chat outbox: order, failure, sending again, discarding and a second account passed.");
