import { readFileSync, renameSync, writeFileSync } from "node:fs";

renameSync("dist-recovery/recovery.html", "dist-recovery/index.html");
const packages = ["react", "react-dom", "scheduler", "lucide-react", "@fontsource/dm-sans"];
writeFileSync("dist-recovery/assets/licenses.txt", packages.map(name =>
  `${name}\n\n${readFileSync(`node_modules/${name}/LICENSE`, "utf8")}`
).join("\n\n---\n\n"));
