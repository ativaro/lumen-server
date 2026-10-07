import { cpSync, mkdirSync } from "node:fs";
const target = new URL("../public/pdfjs/", import.meta.url);
mkdirSync(target, { recursive: true });
for (const name of ["cmaps", "standard_fonts", "wasm", "iccs", "LICENSE"])
  cpSync(
    new URL("../node_modules/pdfjs-dist/" + name, import.meta.url),
    new URL(name, target),
    { recursive: true },
  );
