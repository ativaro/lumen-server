import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import { Services } from "../src/services";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "../src/style.css";
import "../src/appearance.css";
import "../src/panorama.css";

let rows: any[] = [], bodies: any[] = [], hold: (() => void) | null = null;
(window as any).remoteFixture = { bodies, release: () => { hold?.(); hold = null; } };
window.fetch = async (input, init = {}) => {
  const path = String(input), method = init.method ?? "GET";
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
  if (path === "/api/services/mcp") {
    if (method === "GET") return json(rows);
    const body = JSON.parse(String(init.body)); bodies.push(body);
    await new Promise<void>(resolve => { hold = resolve; });
    const old = rows.find(r => r.id === body.id);
    const metadata = { id: body.id, revision: (old?.revision ?? 0) + 1, title: body.title,
      origin: body.url ? new URL(body.url).origin : old.origin, enabled: body.enabled, allow_tools: body.allow_tools,
      has_headers: body.headers === undefined ? old?.has_headers ?? false : Object.keys(body.headers).length > 0,
      allow_plaintext: body.allow_plaintext, target_approval_required: false };
    rows = [...rows.filter(r => r.id !== body.id), metadata]; return json(metadata);
  }
  if (path.startsWith("/api/services/") && method === "DELETE") { rows = rows.filter(r => r.id !== path.split("/").pop()); return json({ ok: true }); }
  if (path === "/api/services/origins") return json([{ origin: "https://remote.test", host_managed: true }]);
  if (path === "/api/services" || path === "/api/services/calls") return json([]);
  throw Error("Unexpected synthetic API route");
};
function Fixture() {
  const [error, setError] = useState("");
  const action = async (fn: () => Promise<unknown>) => { try { await fn(); } catch { setError("Synthetic API error"); } };
  return <main className="panorama" style={{ padding: 24, maxWidth: 960, margin: "auto" }}>
    <h1>Lumen Einstellungen</h1>{error && <p role="alert">{error}</p>}<Services admin action={action} />
  </main>;
}
createRoot(document.getElementById("root")!).render(<Fixture />);
