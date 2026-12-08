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
assert.deepEqual(calls, ["a", "b"], "a failure does not hold up what follows");
box.again("b", {});
answer(2);
await settle();
assert.deepEqual(calls, ["a", "b"], "only what failed is sent again, and what was discarded never");
box.again("a", {});
await settle();
answer(3);
await settle();
assert.deepEqual(calls, ["a", "b", "a"], "again with the same key");
assert.deepEqual(state(), [["a", 3], ["b", 2]]);
console.log("Chat outbox: order, failure and sending again passed.");
