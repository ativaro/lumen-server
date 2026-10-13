import assert from "node:assert/strict";
import { wrapNote, prefixNote, continueNote } from "../src/note-editing.ts";

const apply = (value: string, edit: ReturnType<typeof wrapNote>) => value.slice(0, edit.start) + edit.text + value.slice(edit.end);
assert.equal(apply("Grüße 🌍", wrapNote("Grüße 🌍", 0, 8, "**")), "**Grüße 🌍**");
assert.equal(apply("first\nsecond\nkeep", prefixNote("first\nsecond\nkeep", 0, 13, "- ")), "- first\n- second\nkeep");
for (const [value, expected] of [["- one", "- one\n- "], ["9. one", "9. one\n10. "], ["  - [x] done", "  - [x] done\n  - [ ] "], ["- ", ""]]) {
  const edit = continueNote(value, value.length, value.length);
  assert.ok(edit); assert.equal(apply(value, edit), expected);
}
for (const value of ["```md\n- code", "~~~\n1. code"]) assert.equal(continueNote(value, value.length, value.length), null);
assert.equal(continueNote("- one", 1, 3), null);
assert.equal(continueNote("- one", 2, 2), null);
console.log("PASS: note formatting, Unicode, selection boundaries, lists and fenced code");
