import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import { api, setCsrf } from "../src/api";
import { Backups } from "../src/backups";
import { AppearanceChoice } from "../src/appearance";
import { LanguageSwitch, useLanguage } from "../src/i18n";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "../src/style.css";
import "../src/panorama.css";

function Fixture() {
  useLanguage();
  const [ready, setReady] = useState(false), [error, setError] = useState("");
  const [email, setEmail] = useState("backup-demo@test.invalid"), [password, setPassword] = useState("");
  const action = async (fn: () => Promise<void>) => { try { setError(""); await fn(); } catch (e) { setError(e instanceof Error ? e.message : "Fehler"); } };
  return <div className="panorama" style={{maxWidth:1100,padding:24,margin:"0 auto"}}><p style={{color:"var(--muted)",fontSize:12}}>Lumen · isolierte Sicherungsabnahme</p><AppearanceChoice/><LanguageSwitch/>{error && <p role="alert">{error}</p>}{ready ? <Backups action={action}/> : <form onSubmit={event => { event.preventDefault(); void action(async () => { const result=await api<{csrf:string}>("/auth/login",{email,password}); setCsrf(result.csrf); setReady(true); }); }}><h1>Lumen Testkonto</h1><label>E-Mail<input value={email} onChange={event=>setEmail(event.target.value)}/></label><label>Passwort<input type="password" value={password} onChange={event=>setPassword(event.target.value)}/></label><button className="primary">Anmelden</button></form>}</div>;
}
createRoot(document.getElementById("root")!).render(<Fixture/>);
