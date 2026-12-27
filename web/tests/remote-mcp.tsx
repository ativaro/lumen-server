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
let grants=0,renewals=0,failMetadata=false;
const connectionID='f10a2026-1022-4000-8000-000000000050';
const params=new URLSearchParams(location.search);
if(params.get('vault')==='1')rows=[{id:connectionID,revision:1,title:'Lumen Vault MCP',origin:'https://remote.test',enabled:true,has_headers:false,allow_plaintext:false,allow_tools:true,target_approval_required:false,credential_source:'vault',vault_entry_title:'Synthetic Bearer',grant_expires:new Date(Date.now()+(params.get('short')==='1'?2000:600000)).toISOString()}];
if(params.has('broken'))rows=[{id:connectionID,revision:3,title:'Kaputter Zugang',origin:'https://remote.test',broken:'Lässt sich nicht lesen. Neu verbinden oder entfernen.',enabled:false,has_headers:false,allow_plaintext:false,allow_tools:false,target_approval_required:false,credential_source:'stored',grant_expires:null},
  {id:'f10a2026-1022-4000-8000-000000000052',revision:1,title:'Heiler Zugang',origin:'https://remote.test',enabled:true,has_headers:true,allow_plaintext:false,allow_tools:true,target_approval_required:false,credential_source:'stored'}];
if(params.get('broken')==='all')rows=rows.filter(row=>row.broken);
(window as any).remoteFixture = { bodies, release: () => { hold?.(); hold = null; },status:()=>({rows,grants,renewals,storedWrites:bodies.length}),failMetadata:(value:boolean)=>{failMetadata=value;},externalRevoke:()=>{rows[0].grant_expires=null;rows[0].revision++;} };
window.fetch = async (input, init = {}) => {
  const path = String(input), method = init.method ?? "GET";
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
  if (path === "/api/services/mcp") {
    if (method === "GET") return failMetadata?new Response(JSON.stringify({detail:'Synthetic metadata unavailable.'}),{status:503,headers:{'Content-Type':'application/json'}}):json(rows);
    const body = JSON.parse(String(init.body)); bodies.push(body);
    await new Promise<void>(resolve => { hold = resolve; });
    const old = rows.find(r => r.id === body.id);
    const metadata = { id: body.id, revision: (old?.revision ?? 0) + 1, title: body.title,
      origin: body.url ? new URL(body.url).origin : old.origin, enabled: body.enabled, allow_tools: body.allow_tools,
      has_headers: body.headers === undefined ? old?.has_headers ?? false : Object.keys(body.headers).length > 0,
      allow_plaintext: body.allow_plaintext, target_approval_required: false };
    rows = [...rows.filter(r => r.id !== body.id), metadata]; return json(metadata);
  }
  if(path===`/api/services/mcp/${connectionID}/grant`&&method==='DELETE'){grants++;rows[0].grant_expires=null;rows[0].revision++;return json({ok:true});}
  if(path===`/api/services/mcp/${connectionID}/renew`&&method==='POST'){renewals++;return json({id:'f10a2026-1022-4000-8000-000000000051',scope:'personal',state:'pending',expired:false,action:{kind:'mcp',title:'Lumen Vault MCP',path:'/mcp',connection_id:connectionID,revision:rows[0].revision}});}
  if (path.startsWith("/api/services/") && method === "DELETE") { rows = rows.filter(r => r.id !== path.split("/").pop()); return json({ ok: true }); }
  if (path === "/api/services/directory") return json({ redirect: "https://lumen.test/api/services/mcp/oauth/callback", may_allow: true, entries: [] });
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
