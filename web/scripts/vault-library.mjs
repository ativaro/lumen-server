// Reviewed, fail-closed patch to pinned kdbxweb 2.1.1 before it enters a browser bundle.
import { readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
const path = new URL(
  "../node_modules/kdbxweb/dist/kdbxweb.js",
  import.meta.url,
);
const original =
  "d3b59272b72c8fc0dc340e2ab68940a54669bdbcc5a92e65ace9cb001d9eb169";
const patched =
  "5fc68ae2eb59deb7ca96a89d8219663664908ca4fdb8244919a9807138b08a63";
const hash = (s) => createHash("sha256").update(s).digest("hex");
let source = readFileSync(path, "utf8");
if (hash(source) !== patched) {
  if (hash(source) !== original)
    throw Error("Unknown KDBX dependency bytes; review before building.");
  const start = source.indexOf("// code from this gist:"),
    end =
      source.indexOf("exports.Salsa20 = Salsa20;", start) +
      "exports.Salsa20 = Salsa20;".length;
  source =
    source.slice(0, start) +
    '// Lumen excludes the upstream Salsa20 module: its source has no declared license.\nexports.Salsa20 = class { constructor() { throw new Error("Legacy Salsa20 vaults are unsupported"); } };' +
    source.slice(end);
  source = source.replace("EndOfHeader: 0x0d0ad0a", "EndOfHeader: 0x0d0a0d0a");
  if (hash(source) !== patched) throw Error("Unexpected KDBX patch result.");
  writeFileSync(path, source);
}
