import { test } from "node:test";
import assert from "node:assert/strict";
import { viewKind, TEXT_LIMIT } from "../web/src/file-view.ts";

test("Reader routes documents while keeping active formats inert", () => {
  for (const [name, mime, expected] of [
    ["read.pdf", "application/pdf", "pdf"], ["note.md", "application/octet-stream", "markdown"],
    ["photo.png", "image/png", "image"], ["report.csv", "text/csv", "text"],
    ["drawing.svg", "image/svg+xml", "text"], ["page.html", "text/html", "text"],
    ["recording.mp3", "audio/mpeg", "audio"], ["clip.mp4", "video/mp4", "video"],
    ["report.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "download"],
    ["unknown.bin", "application/octet-stream", "download"],
  ]) assert.equal(viewKind({ name, mime }), expected);
  assert.equal(TEXT_LIMIT, 2097152);
});
