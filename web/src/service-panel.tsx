import { useEffect, useRef } from "react";
import { Check, CircleAlert, LoaderCircle, Minus, X } from "lucide-react";
import { tr } from "./i18n";

const services = [
  ["lumen-server-connector.service", "Serververbindung"],
  ["lumen-watch.service", "Lumen-Wächter"],
  ["lumen-jobs.service", "Auftragsdienst"],
];
function assessment(check: any) {
  if (!check) return null;
  if (check.state === "failed" || check.load === "error")
    return { status: "bad", label: "Problem", detail: "Der Dienst meldet einen Fehler." };
  if (check.load === "not-found")
    return { status: "neutral", label: "Nicht eingerichtet", detail: "Dieser Dienst ist auf dem Gerät nicht installiert." };
  if (check.state === "active")
    return { status: "good", label: "In Ordnung", detail: "Der Dienst läuft." };
  if (check.state === "inactive" && check.expected === "running")
    return { status: "bad", label: "Problem", detail: "Soll laufen, ist aber gestoppt." };
  if (check.state === "inactive" && check.expected === "optional")
    return { status: "good", label: "In Ordnung", detail: "Inaktiv · automatischer Start ist ausgeschaltet." };
  if (check.state === "inactive" && check.expected === "on-demand")
    return { status: "good", label: "In Ordnung", detail: "Bereit · läuft nur bei Bedarf." };
  return { status: "neutral", label: "Unklar", detail: "Der Zustand lässt sich nicht eindeutig bewerten." };
}
export function ServicePanel({ action, name, busy, error, onClose, onRetry, canRetry }: {
  action?: any; name: string; busy: boolean; error: string; onClose: () => void;
  onRetry: () => void; canRetry: boolean;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, []);
  const checks = action?.progress?.checks ?? Object.fromEntries(
    Object.entries(action?.result?.services ?? {}).map(([name, state]) => [name, { state }]),
  );
  const count = Object.keys(checks).length;
  const finished = action && (action.expired || ["completed", "failed", "declined"].includes(action.state));
  const waiting = !action || action.state === "pending";
  const title = !action ? (busy ? "Auftrag wird übermittelt …" : "Noch kein Auftrag bestätigt")
    : action.expired ? "Prüfung abgelaufen"
    : action.state === "failed" || action.state === "declined" ? "Prüfung unterbrochen"
    : action.state === "completed" ? "Prüfung abgeschlossen"
    : waiting ? "Wartet auf Desktop"
    : count === services.length ? "Ergebnisse werden bestätigt …" : "Prüfung läuft …";
  const results = services.map(([id, label]) => ({ id, label, result: assessment(checks[id]) }));
  const good = results.filter(r => r.result?.status === "good").length;
  const bad = results.filter(r => r.result?.status === "bad").length;
  const unclear = results.filter(r => r.result?.status === "neutral").length;
  return <aside className="service-panel" aria-label={tr("Diensteprüfung")} onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } }}>
    <div className="service-panel-heading"><div><small>{name}</small><h2 tabIndex={-1} ref={heading}>{tr("Diensteprüfung")}</h2></div>
      <button className="dw-text" onClick={onClose} aria-label={tr("Prüfpanel schließen")}><X size={20}/></button></div>
    <div className="service-summary">
      <div className="service-ring" role="progressbar" aria-label={tr("Geprüfte Dienste")} aria-valuemin={0} aria-valuemax={3} aria-valuenow={count} style={{ background: `conic-gradient(var(--accent) ${count / 3 * 100}%, var(--line) 0)` }}><div><strong>{count} / 3</strong><small>{tr("geprüft")}</small></div></div>
      <div aria-live="polite"><h3>{tr(title)}</h3><p>{tr(waiting ? "Die Prüfung beginnt beim nächsten Kontakt des Desktops." : "Dienst für Dienst. Ergebnisse sofort sichtbar.")}</p></div>
    </div>
    <div className="service-counts" aria-live="polite"><span>{good} {tr("in Ordnung")}</span><span>{bad} {tr(bad === 1 ? "Problem" : "Probleme")}</span><span>{unclear ? `${unclear} ${tr("unklar")}` : `${3-count} ${tr("offen")}`}</span></div>
    <div className="service-checks">{results.map(({ id, label, result }) => {
      const current = !finished && action?.progress?.current === id;
      const Icon = result ? result.status === "good" ? Check : result.status === "bad" ? CircleAlert : Minus : current ? LoaderCircle : Minus;
      return <div className="service-row" key={id}><span className={`service-icon ${result?.status ?? (current ? "checking" : "waiting")}`}><Icon size={17}/></span>
        <div><strong>{tr(label)}</strong><small>{tr(result?.detail ?? (finished ? "Nicht geprüft" : current ? "Wird gerade geprüft …" : "Wartet auf Prüfung"))}</small></div>
        <span className={`service-badge ${result?.status ?? "waiting"}`}>{tr(result?.label ?? (finished ? "Nicht geprüft" : current ? "Prüft …" : "Wartet"))}</span></div>;
    })}</div>
    {(bad > 0 || unclear > 0 || action?.state === "failed" || action?.expired) && <div className="service-explanation"><strong>{tr(bad ? "Bitte prüfen" : "Prüfung nicht eindeutig")}</strong><p>{tr("Es wurde nichts automatisch verändert. Prüfe bei Problemen die betroffenen Dienste am Desktop.")}</p><details><summary>{tr("Was bedeutet das?")}</summary><p>{tr("Aktive Dienste sind in Ordnung. Inaktive Dienste mit ausgeschaltetem Autostart sind zulässig. Ein zum Start eingerichteter, aber gestoppter Dienst wird als Problem gemeldet. Fehlende oder nicht lesbare Dienste werden separat angezeigt.")}</p></details></div>}
    {error && !action && <p role="alert">{error}</p>}
    <div className="service-panel-footer"><span>{tr("Nur geprüft. Nichts verändert.")}</span><button className="dw-text" disabled={!canRetry || busy || (action && !finished)} onClick={onRetry}>{tr("Erneut prüfen")}</button></div>
  </aside>;
}
