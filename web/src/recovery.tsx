import { tr, textsReady, choose, useLanguage, LanguageSwitch } from "./i18n";
import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { DiagnosticReport, OfflineHelp, ReportView } from "./diagnostics";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "./appearance.css";

const themes = [["graphite","Graphit"],["glass","Glas"],["atelier","Atelier"],["midnight","Mitternacht"]];
const lumenMark = new URL("../public/app-icons/web/lumen-mark.svg", import.meta.url).href;
async function request(path: string, method = "GET", body?: unknown, csrf = "") {
  const response = await fetch(path, {method, credentials:"same-origin", redirect:"error", signal:AbortSignal.timeout(12000), headers:{...(body ? {"content-type":"application/json"} : {}), ...(csrf ? {"x-lumen-diagnostics-csrf":csrf} : {})}, body:body ? JSON.stringify(body) : undefined});
  if (!response.ok) throw Object.assign(new Error("diagnostics_request_failed"), {status:response.status});
  return response.json();
}
function Recovery() {
  useLanguage();
  const [theme, setTheme] = useState("graphite");
  const [csrf, setCsrf] = useState("");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<DiagnosticReport | null>(null);
  const [error, setError] = useState("");
  const [initializing, setInitializing] = useState(true);
  const pending = useRef(false);
  useEffect(() => { let active = true; request("/api/session").then(result => {if(active)setCsrf(result.csrf);}).catch(() => {}).finally(() => {if(active)setInitializing(false);}); return () => {active=false;}; }, []);
  async function perform(operation: () => Promise<void>) {
    if (pending.current) return;
    pending.current = true; setBusy(true); setError("");
    try { await operation(); } catch (error) {
      const status = (error as {status?:number}).status;
      if (status === 401) {setCsrf(""); setReport(null);}
      setError(status === 401 ? "Der Betreiberschlüssel stimmt nicht oder die Sitzung ist abgelaufen." : status === 429 ? "Zu viele Versuche. Bitte eine Minute warten." : "Der Diagnosezugang antwortet nicht oder hat die Anfrage abgewiesen. Die Hilfe bleibt verfügbar.");
    } finally {pending.current=false; setBusy(false);}
  }
  return <main className="recovery-shell recovery-main"><header className="recovery-top"><div className="recovery-brand"><img className="recovery-mark" src={lumenMark} alt=""/>{tr("Lumen · Hilfe und Diagnose")}</div><LanguageSwitch/><select aria-label={tr("Darstellung")} value={theme} onChange={event => {setTheme(event.target.value); document.documentElement.dataset.theme=event.target.value;}}>{themes.map(([id,name]) => <option key={id} value={id}>{tr(name)}</option>)}</select></header>
    {initializing ? <p role="status">{tr("Diagnosezugang wird geprüft …")}</p> : !csrf ? <form className="recovery-login" onSubmit={event => {event.preventDefault(); const value=key; setKey(""); void perform(async () => {const session=await request("/api/session","POST",{key:value}); setCsrf(session.csrf);});}}><h1>{tr("Hilfe, wenn Lumen selbst ausfällt.")}</h1><p>{tr("Dieser Zugang arbeitet unabhängig von der normalen Lumen-Anmeldung, App-Datenbank und KI. Der Betreiberschlüssel wurde bei der Servereinrichtung erzeugt.")}</p><label htmlFor="operator-key">{tr("Betreiberschlüssel")}</label><input id="operator-key" type="password" autoComplete="off" required minLength={64} maxLength={64} value={key} onChange={event => setKey(event.target.value)} spellCheck={false}/><button className="diagnostic-primary" disabled={busy}>{tr("Geschützt anmelden")}</button></form> : <><div className="recovery-session"><span>{tr("Unabhängige Betreibersitzung · höchstens 15 Minuten")}</span><button disabled={busy} onClick={() => void perform(async () => {await request("/api/session","DELETE",undefined,csrf); setCsrf(""); setReport(null);})}>{tr("Abmelden")}</button></div><ReportView report={report} busy={busy} onCheck={() => void perform(async () => {setReport(null); setReport(await request("/api/report"));})}/></>}
    {error && <p className="diagnostic-error" role="alert">{tr(error)}</p>}{csrf && <section className="diagnostic-access"><h2>{tr("Serverneustart")}</h2><p>{tr("In diesem Stand gesperrt: Die sichere Unterbrechung laufender Arbeiten ist noch nicht unabhängig nachgewiesen. Es wird kein Container auf Verdacht neu gestartet.")}</p></section>}<OfflineHelp/><p className="recovery-foot">{tr("Keine KI-Aufträge. Keine persönlichen Inhalte im Prüfbericht. Fehlende Messwerte bleiben ausdrücklich offen.")}</p></main>;
}
document.body.classList.add("recovery-page");
// This page has an address of its own, so the choice made in Lumen does not reach it: until one is made here, it
// speaks the browser's language.
void textsReady.then(() => {
  try { if (localStorage.getItem("lumen-language")) return; } catch {}
  if (!navigator.language.startsWith("de")) return choose("en", false);
}).then(() => { document.title = tr("Lumen · Hilfe und Diagnose"); createRoot(document.getElementById("root")!).render(<Recovery/>); });
