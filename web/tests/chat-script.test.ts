// node --experimental-strip-types tests/chat-script.test.ts
import assert from "node:assert/strict";
import { lineAt, NEAR, offsets, parts, stamp, type Line } from "../src/chat-script.ts";

const line = (number: number, seconds: number): Line => ({ number, at: new Date(Date.UTC(2026, 11, 19, 10, 2, 7) + seconds * 1000).toISOString(), from: "Mira", words: "x" });
const lines = [0, 40, 130, 252, 252, 800, 4530].map((seconds, at) => line(at + 1, seconds));

// The seconds count from the first sentence, whole seconds, and never below it.
assert.deepEqual(offsets(lines), [0, 40, 130, 252, 252, 800, 4530]);
assert.deepEqual(offsets([]), []);
assert.deepEqual(offsets([line(1, 5.9), line(2, 12.4)]), [0, 6]);
// Minutes may pass 59.
assert.equal(stamp(0), "00:00");
assert.equal(stamp(252), "04:12");
assert.equal(stamp(4530), "75:30");

// A time names the line said then; of two at one moment the earlier; near is near enough, far is none.
assert.deepEqual(lineAt(lines, 40), { index: 1, exact: true });
assert.deepEqual(lineAt(lines, 252), { index: 3, exact: true });
assert.deepEqual(lineAt(lines, 252 + NEAR), { index: 3, exact: true });
assert.deepEqual(lineAt(lines, 4530), { index: 6, exact: true });
assert.deepEqual(lineAt(lines, 1800), { index: 5, exact: false }, "no line is near 30:00: the nearest is not claimed");
assert.deepEqual(lineAt(lines, 2000), { index: 5, exact: false });
assert.deepEqual(lineAt(lines, 400), { index: 3, exact: false });
assert.deepEqual(lineAt([], 5), { index: -1, exact: false });

// Times in words: only [mm:ss] is one; the words around stay as they are.
assert.deepEqual(parts("Kein Zeitpunkt hier."), ["Kein Zeitpunkt hier."]);
assert.deepEqual(parts("Der Umzug bleibt. [00:40]"), ["Der Umzug bleibt. ", { stamp: "00:40", seconds: 40 }]);
assert.deepEqual(parts("[04:12] Transporter, [13:20] Keller"), [{ stamp: "04:12", seconds: 252 }, " Transporter, ", { stamp: "13:20", seconds: 800 }, " Keller"]);
assert.deepEqual(parts("lang [75:30] vorbei"), ["lang ", { stamp: "75:30", seconds: 4530 }, " vorbei"]);
assert.deepEqual(parts("kurz [4:12]"), ["kurz ", { stamp: "04:12", seconds: 252 }]);
for (const not of ["[10:75]", "(04:12)", "[04:12", "[ab:cd]", "[1:2:3]", "[1234:00]", "04:12", "[10:41:12]"]) assert.deepEqual(parts(not), [not], not);
console.log("chat-script ok");
