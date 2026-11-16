import { useEffect, useRef, useState } from "react";
import { Check, CircleHelp, FileText, RefreshCw, ShieldCheck, Unplug } from "lucide-react";
import { api } from "./api";
import "./diagnostics.css";

export type DiagnosticCheck = { id: string; status: "passed" | "failed" | "unavailable" | "skipped"; code: string; source: string; checked_at: number; elapsed_ms: number };
export type DiagnosticReport = { format: number; checked_at: number; checks: DiagnosticCheck[] };
const names: Record<string, string> = {diagnostics:"Diagnoseansicht", api:"Lumen-API", runtime:"Serverdienste", database:"Datenbank", storage:"Speicher", model:"KI-Verbindung", worker:"Hintergrunddienst",container_api:"API-Prozess",container_worker:"Hintergrundprozess",container_web:"Weboberfläche", "container_code-runtime":"Code-Laufzeit",container_rest:"Sicherungsdienst",database_runtime:"Datenbankprozess"};
const states = {passed:"Bestätigt", failed:"Bitte prüfen", unavailable:"Nicht prüfbar", skipped:"Nicht geprüft"};
const messages: Record<string, string> = {
  available:"Die Diagnose funktioniert ohne KI.", responding:"Diese angemeldete Anfrage wurde beantwortet.",
  ready:"Die Bereitschaftsprüfung wurde beantwortet.", public_status_ready:"Der öffentliche Lumen-Status antwortet. Kein Nachweis aller Funktionen.",
  read_completed:"Die angemeldete Datenbankabfrage war erfolgreich.", configured_not_tested:"Eine Verbindung ist eingerichtet. Es wurde kein Modellauftrag gestartet.",
  not_configured:"Für diesen Prüfweg ist noch keine Verbindung eingerichtet.", not_checked:"Es liegt kein aktueller Messwert vor.",
  no_model_request:"Die technische Prüfung benötigt kein Sprachmodell.", connection_failed:"Keine Verbindung. Hostausfall und Netzunterbrechung sind von hier nicht unterscheidbar.",
  timeout:"Die begrenzte Prüfung ist abgelaufen. Der tatsächliche Zustand bleibt offen.", unexpected_redirect:"Die Adresse leitet unerwartet weiter. Serveradresse prüfen.",
  not_ready:"Die Bereitschaftsprüfung wurde nicht bestanden.", invalid_response:"Die Antwort ist kein gültiger Lumen-Status.",
  runtime_ready:"Die Laufzeit meldet Bereitschaft. Das ersetzt keinen vollständigen Funktionstest.", running_not_ready:"Der Prozess läuft, seine Bereitschaft ist nicht bestätigt.",
  terminated:"Die Laufzeit meldet einen beendeten Prozess. Die Ursache ist noch nicht belegt.", waiting:"Der Prozess wartet auf den Start. Die Ursache ist noch nicht belegt.", state_unknown:"Es liegt kein eindeutiger Laufzeitzustand vor.",
  permission_denied:"Der unabhängige Prüfer hat dafür keine Leseberechtigung.", observer_unreachable:"Der unabhängige Laufzeitprüfweg antwortet nicht.",
  database_ready:"Der feste Lesetest war erfolgreich. Persönliche Inhalte wurden nicht ausgelesen.", database_unreachable:"Der unabhängige Datenbanktest ist fehlgeschlagen.",
  storage_ready:"Die konfigurierte Einbindung und freie Reserve wurden geprüft.", storage_low:"Die freie Reserve liegt unter dem eingerichteten Mindestwert.", storage_unavailable:"Die konfigurierte Einbindung ist nicht prüfbar.",
};

export function reportText(report: DiagnosticReport) {
  return ["Lumen · Technische Diagnose", new Date(report.checked_at * 1000).toLocaleString(), "",
    ...report.checks.map(row => `${names[row.id] ?? "Komponente"}: ${states[row.status]} · ${messages[row.code] ?? "Kein eindeutiger Befund."} (Quelle: ${row.source}; ${row.elapsed_ms} ms)`),
    "", "Keine Gesprächs-, Datei- oder Zugangsdaten enthalten. Kein pauschaler Nachweis aller Lumen-Funktionen."].join("\n");
}

export function ReportView({report, busy, onCheck}: {report: DiagnosticReport | null; busy: boolean; onCheck: () => void}) {
  const [details, setDetails] = useState(false);
  const failed = report?.checks.find(row => row.status === "failed");
  const unavailable = report?.checks.find(row => row.id === "api" && row.status === "unavailable");
  return <section className="diagnostic" aria-busy={busy}>
    <header className="diagnostic-heading"><div><p className="diagnostic-eyebrow">LUMEN · HILFE & DIAGNOSE</p><h1>Was funktioniert gerade?</h1><p>Klare Prüfungen und passende nächste Schritte. Auch ohne KI.</p></div>
      <button className="diagnostic-primary" disabled={busy} onClick={onCheck}><RefreshCw size={16}/>{busy ? "Wird geprüft …" : report ? "Erneut prüfen" : "Prüfung starten"}</button></header>
    <div className="diagnostic-summary" role="status" aria-live="polite"><ShieldCheck size={24}/><div><h2>{busy ? "Die Grundlagen werden geprüft." : unavailable ? "Der Lumen-Server antwortet nicht." : failed?.id === "model" ? "Es ist keine KI-Verbindung eingerichtet." : failed ? "Eine Komponente braucht Aufmerksamkeit." : report ? "Die verfügbaren Prüfungen sind abgeschlossen." : "Bereit, wenn etwas nicht funktioniert."}</h2>
      <p>{unavailable ? "Solange kein aktueller Hostbefund vorliegt, bleibt der Zustand seiner Dienste unbekannt." : "Du siehst je Komponente, was tatsächlich geprüft wurde. Fehlende Prüfwege werden ausdrücklich ausgewiesen."}</p></div></div>
    <div className="diagnostic-rows">{report ? report.checks.map(row => <div className="diagnostic-row" key={row.id}>
      <div><strong>{names[row.id] ?? "Serverkomponente"}</strong><p>{messages[row.code] ?? "Kein eindeutiger Befund."}</p>{details && <small>Quelle: {row.source} · {new Date(row.checked_at * 1000).toLocaleTimeString()} · {row.elapsed_ms} ms</small>}</div>
      <span className="diagnostic-state" data-state={row.status}>{row.status === "passed" ? <Check size={16}/> : row.status === "failed" ? <Unplug size={16}/> : <CircleHelp size={16}/>} {states[row.status]}</span>
    </div>) : <p className="diagnostic-empty">Eine Prüfung liest technische Zustände. Sie ändert keine Einstellungen und sendet keinen Modellauftrag.</p>}</div>
    {report && <footer className="diagnostic-actions"><button onClick={() => setDetails(value => !value)} aria-expanded={details}>{details ? "Details ausblenden" : "Quelle & Zeitpunkt"}</button>
      <button onClick={() => { const url = URL.createObjectURL(new Blob([reportText(report)], {type:"text/plain;charset=utf-8"})); const a = document.createElement("a"); a.href = url; a.download = "lumen-diagnose.txt"; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); }}><FileText size={16}/>Prüfbericht speichern</button></footer>}
  </section>;
}

export function OfflineHelp() {
  return <details className="diagnostic-help"><summary>Wenn der ganze Server nicht antwortet</summary><ol><li>Gespeicherte Serveradresse, Internet und gegebenenfalls VPN prüfen.</li><li>Den Server über ein anderes erreichbares Gerät oder Netz öffnen.</li><li>Als Betreiber den Host oder die VM über den getrennt eingerichteten Zugang prüfen.</li></ol><p>Ein vollständiger Hostausfall kann auch den Diagnosezugang treffen. Von hier wird dann kein Containerzustand behauptet und kein Neustart ausgelöst.</p></details>;
}

export function DiagnosticsSettings() {
  const [report, setReport] = useState<DiagnosticReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [origin, setOrigin] = useState("");
  const pending = useRef(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function check() {
    if (pending.current) return;
    pending.current = true; setBusy(true); setError(""); setReport(null);
    controller.current = new AbortController();
    try { const result = await api<{report:DiagnosticReport; diagnostics_origin:string|null}>("/diagnostics", undefined, "GET", controller.current.signal); setReport(result.report); setOrigin(result.diagnostics_origin ?? ""); }
    catch { if (!controller.current.signal.aborted) setError("Die normale Lumen-Anmeldung oder API antwortet nicht. Nutze den separat eingerichteten Diagnosezugang oder die Hilfe unten."); }
    finally { pending.current = false; setBusy(false); }
  }
  return <div className="diagnostic-settings"><ReportView report={report} busy={busy} onCheck={() => void check()}/>{error && <p className="diagnostic-error" role="alert">{error}</p>}
    <section className="diagnostic-access"><h2>Unabhängiger Diagnosezugang</h2><p>Arbeitet außerhalb der Lumen-App mit eigener Betreiberanmeldung. Merke Dir die Adresse auch für einen Ausfall.</p>
      {origin ? <a className="diagnostic-link" href={origin} target="_blank" rel="noopener noreferrer">Diagnosezugang öffnen · {new URL(origin).host}</a> : <p className="diagnostic-muted">Die Adresse wird bei der Prüfung angezeigt, sofern der Betreiber einen Zugang eingerichtet hat.</p>}</section><OfflineHelp/></div>;
}
