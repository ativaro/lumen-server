import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import english from "./src/en.json";

// Keep only the German templates that format a date or contain another program message.
// That way a German page can read the same field markers without downloading the English dictionary.
const regional = Object.fromEntries(Object.entries(english)
  .filter(([, value]) => /\{[dt]\d+\}/.test(value))
  .map(([key, value]) => [key, key.replace(/\{(\d+)\}/g, (slot, n) =>
    value.includes("{d" + n + "}") ? "{d" + n + "}" : value.includes("{t" + n + "}") ? "{t" + n + "}" : slot)]));
export default defineConfig({
  define: { __LUMEN_REGIONAL__: JSON.stringify(regional) },
  plugins: [react()],
  build: { manifest: 'app-assets.json', rollupOptions: { input: { main: "index.html", mobileVault: "mobile-vault.html", inboxOffline: 'inbox-offline.html' } } },
  server: { proxy: { "/api": "http://127.0.0.1:18671" } },
});
