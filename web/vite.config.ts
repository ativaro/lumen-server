import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
export default defineConfig({
  plugins: [react()],
  build: { manifest: 'inbox-assets.json', rollupOptions: { input: { main: "index.html", mobileVault: "mobile-vault.html", inboxOffline: 'inbox-offline.html' } } },
  server: { proxy: { "/api": "http://127.0.0.1:18671" } },
});
