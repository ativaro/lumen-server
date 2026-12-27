// node --experimental-strip-types tests/chat-files.test.ts
import assert from "node:assert/strict";
import { added, dropped, each, overflow, pasted, textFile, together } from "../src/chat-files.ts";

const file = (name: string, type = "text/plain") => new File(["x"], name, { type });
const names = (rows: { file: File }[]) => rows.map(row => row.file.name);

// What is picked later waits after what waits already; a voice message stays one.
const two = added(null, [file("a"), file("b")])!;
assert.deepEqual(names(each(added(two, [file("c")])!)), ["a", "b", "c"]);
const voice = added({ file: file("v.wav"), voice: 4 }, [file("a")])!;
assert.deepEqual(each(voice).map(row => row.voice), [4, undefined]);
// Taking out the first leaves the others; taking out all leaves nothing.
assert.deepEqual(names(each(together(each(two).slice(1))!)), ["b"]);
assert.equal(together([]), null);

const clipboard = (types: string[], files: File[]) => ({ types, files }) as unknown as DataTransfer;
const picture = file("image.png", "image/png");
// Words copied out of a program that lays a picture of them beside them stay words.
assert.deepEqual(pasted(clipboard(["text/plain", "text/html", "Files"], [picture]), "Bild"), []);
assert.deepEqual(pasted(clipboard(["text/plain"], []), "Bild"), []);
const [shot, second, kept] = pasted(clipboard(["Files"], [picture, picture, file("Rechnung.pdf")]), "Bild");
assert.match(shot.name, /^Bild \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.png$/);
assert.equal(shot.type, "image/png");
assert.notEqual(shot.name, second.name);
assert.equal(kept.name, "Rechnung.pdf");

// A folder is no file.
const item = (name: string, folder = false) => ({ kind: "file", getAsFile: () => file(name), webkitGetAsEntry: () => ({ isDirectory: folder }) });
assert.deepEqual(dropped({ items: [item("a"), item("Ordner", true), { kind: "string" }] } as unknown as DataTransfer).map(row => row.name), ["a"]);
console.log("ok");

// What does not fit into the field is named, so that it is not cut: what a paste replaces counts, and a line break once.
const field = (value: string, selected = 0) => ({ value, maxLength: 10, selectionStart: 0, selectionEnd: selected }) as HTMLTextAreaElement;
const words = (text: string) => ({ getData: () => text }) as unknown as DataTransfer;
assert.equal(overflow(field("123456"), words("7890")), "");
assert.equal(overflow(field("123456"), words("78901")), "78901");
assert.equal(overflow(field("123456", 1), words("78901")), "");
assert.equal(overflow(field("12345678"), words("\r\n9")), "");
assert.match(textFile("x").name, /^Text \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.txt$/);
