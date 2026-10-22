import { realpathSync } from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
export default defineConfig({ plugins: [react()], server: { host: "127.0.0.1", port: 18689, strictPort: true,
  fs: { allow: [process.cwd(), realpathSync("node_modules")] } } });
