import { useEffect, useRef } from "react";
import { Check, CircleAlert, LoaderCircle, Minus, X } from "lucide-react";
import { tr, locale } from "./i18n";
import { ServicePanel } from "./service-panel";
import { gib } from "./native-apps";

export const actionLabels: Record<string, string> = {
  services: "Dienste prüfen", "update-check": "Updates prüfen",
  "restart-watch": "Lumen-Wächter neu starten", "restart-jobs": "Lumen-Auftragsdienst neu starten",
  "update-apply": "Geprüftes Update installieren", system_snapshot: "Systemstatus", wake: "Wake-on-LAN",
  companion: "Lumen Companion öffnen", system: "Lumen System öffnen", artifact: "Datei übergeben",
};
export const actionOperation = (action: any): string => action?.management?.operation ?? action?.app ?? "artifact";
export const actionTitle = (action: any) => tr(actionLabels[actionOperation(action)] ?? "App öffnen");

type PanelProps = {
  action?: any; operation: string; name: string; busy: boolean; error: string; lastSeen?: string | null;
  onClose: () => void; onRetry?: () => void;
};
export function ActionPanel(props: PanelProps) {
  return props.operation === "services" ? <ServicePanel {...props} canRetry={!!props.onRetry} onRetry={props.onRetry ?? (() => {})} /> : <OperationPanel {...props} />;
}
function OperationPanel({ action, operation, name, busy, error, lastSeen, onClose, onRetry }: PanelProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, [operation, action?.id]);
  const complete = action?.state === "completed";
  const stopped = action?.expired || ["failed", "declined"].includes(action?.state);
  const running = !stopped && action?.state === "claimed";
  const accepted = ["claimed", "completed", "failed"].includes(action?.state);
  const count = complete ? 3 : accepted ? 2 : action ? 1 : 0;
  const title = !action ? (busy ? "Auftrag wird übermittelt …" : "Noch kein Auftrag bestätigt")
    : action.expired ? "Abgelaufen" : action.state === "declined" ? "Abgelehnt"
    : action.state === "failed" ? "Fehlgeschlagen" : complete ? "Abgeschlossen"
    : running ? "In Arbeit" : "Wartet auf Desktop";
  const working: Record<string, string> = {
    "update-check": "Der Desktop ermittelt die verfügbare Lumen-Version.",
    "update-apply": "Der Desktop installiert die zuvor geprüfte Lumen-Version.",
    "restart-watch": "Der Desktop startet den Lumen-Wächter neu.",
    "restart-jobs": "Der Desktop startet den Auftragsdienst neu.",
    system_snapshot: "Der Desktop liest die aktuellen Systemwerte.",
    wake: "Das sendende Gerät verarbeitet die Weckanfrage.",
  };
  const connected = complete && operation === "wake" && lastSeen &&
    Date.parse(lastSeen) > Date.parse(action.created) && Date.now() - Date.parse(lastSeen) < 90000;
  const result = action?.result;
  const rows = [
    { label: "Übermittelt", done: !!action, current: !action && busy, detail: action ? "Auftrag vom Server bestätigt." : "Wartet auf Bestätigung des Servers." },
    { label: "Am Desktop", done: accepted, current: false, detail: accepted ? "Desktop hat den Auftrag übernommen." : stopped ? "Übernahme nicht bestätigt." : "Wartet auf den nächsten Gerätekontakt." },
    { label: "Ergebnis", done: complete, current: running, detail: complete ? "Ergebnis empfangen." : running ? (working[operation] ?? "Der Desktop verarbeitet die Übergabe.") : "Noch kein bestätigtes Ergebnis." },
  ];
  return <aside className="service-panel" aria-label={tr("Aktionsfortschritt")} onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } }}>
    <div className="service-panel-heading"><div><small>{name}</small><h2 ref={heading} tabIndex={-1}>{tr(actionLabels[operation] ?? "Geräteauftrag")}</h2></div>
      <button className="dw-text" aria-label={tr("Aktionspanel schließen")} onClick={onClose}><X size={20}/></button></div>
    <div className="service-summary"><div className="service-ring" role="progressbar" aria-label={tr("Bestätigte Schritte")} aria-valuemin={0} aria-valuemax={3} aria-valuenow={count} style={{ background: `conic-gradient(var(--accent) ${count / 3 * 100}%, var(--line) 0)` }}><div><strong>{count} / 3</strong><small>{tr("bestätigt")}</small></div></div>
      <div aria-live="polite"><h3>{tr(title)}</h3><p>{tr(running ? (working[operation] ?? "Der Desktop verarbeitet die Übergabe.") : "Fortschritt anhand bestätigter Rückmeldungen.")}</p></div></div>
    <div className="service-checks" aria-live="polite">{rows.map((row, i) => {
      const failed = stopped && i === (accepted ? 2 : 1);
      const status = row.done ? "good" : failed ? "bad" : row.current ? "checking" : "waiting";
      const Icon = row.done ? Check : failed ? CircleAlert : row.current ? LoaderCircle : Minus;
      return <div className="service-row" key={row.label}><span className={`service-icon ${status}`}><Icon size={17}/></span><div><strong>{tr(row.label)}</strong><small>{tr(row.detail)}</small></div><span className={`service-badge ${status}`}>{tr(row.done ? "Bestätigt" : failed ? title : row.current ? "In Arbeit" : "Offen")}</span></div>;
    })}</div>
    {complete && <div className="service-explanation action-result"><h3>{tr("Ergebnis")}</h3>
      {operation === "wake" ? <p>{tr(connected ? "Gerät wieder verbunden" : "Wecksignal gesendet. Auf Verbindung des Geräts warten.")}</p>
        : result?.version ? <><p>{tr(operation === "update-apply" ? "Installierte Version" : "Geprüfte Version")}</p><code>{result.version}</code></>
        : operation === "system_snapshot" && result ? <>{[
          ["CPU", result.cpu == null ? tr("Nicht verfügbar") : result.cpu + " %"],
          ["RAM", gib(result.memory_used) + " / " + gib(result.memory_total)],
          ["Speicher", gib(result.disk_used) + " / " + gib(result.disk_total)],
          ["Gemessen", result.measured ? new Date(result.measured).toLocaleString(locale()) : tr("Nicht verfügbar")],
        ].map(([label,value]) => <div className="dw-info-line" key={label}><span>{tr(label)}</span><strong>{value}</strong></div>)}</>
        : result?.services ? <>{Object.entries(result.services).map(([id,state]) => <div className="dw-info-line" key={id}><span>{tr(({"lumen-watch.service":"Lumen-Wächter","lumen-jobs.service":"Auftragsdienst","lumen-server-connector.service":"Serververbindung"} as Record<string,string>)[id] ?? id)}</span><strong>{tr(({active:"Aktiv",inactive:"Inaktiv",failed:"Fehler",activating:"Startet",deactivating:"Wird beendet",unknown:"Unbekannt"} as Record<string,string>)[String(state)] ?? "Unbekannt")}</strong></div>)}</>
        : <p>{tr("Übergabe vom Desktop bestätigt.")}</p>}
    </div>}
    {stopped && <div className="service-explanation"><strong>{tr(title)}</strong><p>{tr("Kein erfolgreicher Abschluss bestätigt. Prüfe die Verbindung und den Zustand am Desktop, bevor du eine Änderung erneut startest.")}</p></div>}
    {error && <p role="alert">{error}</p>}
    <div className="service-panel-footer"><span>{tr("Schließen beendet den Auftrag nicht.")}</span>{onRetry && <button className="dw-text" disabled={busy || (!!action && !complete && !stopped)} onClick={onRetry}>{tr("Erneut prüfen")}</button>}</div>
  </aside>;
}
