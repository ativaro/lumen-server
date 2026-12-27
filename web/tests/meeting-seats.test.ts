// usage: node --experimental-strip-types web/tests/meeting-seats.test.ts
import assert from "node:assert/strict";
import { seats } from "../src/meeting-seats.ts";

assert.deepEqual(seats([], ["a", "b", "c"]), ["a", "b", "c"]);
// The order in which they are wanted moves nobody.
assert.deepEqual(seats(["a", "b", "c"], ["c", "a", "b"]), ["a", "b", "c"]);
// Who comes takes the place of who goes.
assert.deepEqual(seats(["a", "b", "c"], ["d", "a", "c"]), ["a", "d", "c"]);
// More places, and fewer: the others keep theirs.
assert.deepEqual(seats(["a", "b"], ["c", "a", "b"]), ["a", "b", "c"]);
assert.deepEqual(seats(["a", "b", "c"], ["c", "a"]), ["a", "c"]);
