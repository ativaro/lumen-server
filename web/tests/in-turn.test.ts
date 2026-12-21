// node --experimental-strip-types tests/in-turn.test.ts
import assert from "node:assert/strict";
import { inTurn } from "../src/refresh-queue.ts";

const turn = inTurn(), said: string[] = [];
let release = () => {};
turn(() => new Promise<void>(done => { release = () => { said.push("first"); done(); }; }));
turn(async () => { said.push("second"); throw Error("lost"); });
turn(async () => { said.push("third"); });
const all = turn();
await Promise.resolve();
assert.deepEqual(said, [], "nothing starts beside the first");
release();
await all;
assert.deepEqual(said, ["first", "second", "third"], "in order, and a failure holds nothing up");
console.log("ok");
