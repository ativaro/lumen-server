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

box.add({ key: "a", chat: "1" });
box.add({ key: "b", chat: "1" });
box.add({ key: "c", chat: "1" });
await settle();
assert.deepEqual(calls, ["a"], "one after the other");
assert.deepEqual(state(), [["a", "unterwegs"], ["b", "unterwegs"], ["c", "unterwegs"]]);
box.drop(row => row.key === "c");
answer(new Error("weg"));
await settle();
assert.deepEqual(calls, ["a"], "what did not go holds back what was written after it");
box.add({ key: "d", chat: "1" });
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
box.add({ key: "e", chat: "1" });
box.add({ key: "f", chat: "2" });
await settle();
assert.deepEqual(calls.slice(4), ["f"], "another chat does not wait");
answer(1);
box.drop(row => row.key === "d");
await settle();
assert.deepEqual(calls.slice(4), ["f", "e"], "discarding lets the next one go, and what was discarded never");
answer(3);
await settle();
assert.deepEqual(state(), [["a", 1], ["b", 2], ["e", 3], ["f", 1]]);
console.log("Chat outbox: order, failure, sending again and discarding passed.");
