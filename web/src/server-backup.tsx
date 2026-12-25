import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { locale, tr, useLanguage } from "./i18n";

import guideEnglish from "../../docs/server-recovery.md?url";
import guideGerman from "../../docs/server-recovery.de.md?url";

type Job = {
  running: boolean; failed: boolean; finished: number | null;
  last_success: number | null; next: number | null;
};
type Status = {
  configured: false;
} | {
  configured: true; online: boolean; requested: boolean;
  report: { generation: string; device: string; observed: number; full: Job; database: Job | null; start_failed: boolean };
};

function date(seconds: number) {
  const time = new Date(seconds * 1000);
  return <time dateTime={time.toISOString()}>{time.toLocaleString(locale(), {dateStyle: "medium", timeStyle: "short"})}</time>;
}

function JobStatus({title, job, online}: {title: string; job: Job; online: boolean}) {
  return <div className="settings-row"><span>
    <strong>{title}</strong>
    {job.running && <small>{tr(online ? "Sicherung läuft." : "Beim letzten Kontakt lief die Sicherung.")}</small>}
    {job.failed && !job.running && <small>{tr("Der letzte Versuch ist fehlgeschlagen. Prüfe das Protokoll auf dem Sicherungsgerät.")}</small>}
    <small>{job.last_success ? <>{tr("Zuletzt gesichert")} · {date(job.last_success)}</> : tr("Noch keine erfolgreiche Sicherung gemeldet.")}</small>
    <small>{job.next ? <>{tr("Nächster geplanter Start")} · {date(job.next)}</> : tr("Kein nächster Termin gemeldet.")}</small>
  </span></div>;
}

export function ServerBackup({active}: {active: boolean}) {
  const guide = useLanguage() === "en" ? guideEnglish : guideGerman;
  const [status, setStatus] = useState<Status | null>(null);
  const [error, setError] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [sending, setSending] = useState(false);
  const sequence = useRef(0);
  const pending = useRef(false);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      const current = sequence.current;
      try {
        const value = await api<Status>("/server-backup", undefined, "GET", controller.signal);
        if (!controller.signal.aborted && current === sequence.current && !pending.current) {
          setStatus(value);
          setError("");
        }
      } catch (e) {
        if (!controller.signal.aborted && current === sequence.current && !pending.current) {
          setError((e as Error).message);
          setStatus(null);
        }
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(load, 10000);
      }
    }
    void load();
    return () => {controller.abort(); clearTimeout(timer); setConfirm(false);};
  }, [active]);

  async function start() {
    if (pending.current || !status?.configured) return;
    pending.current = true;
    sequence.current++;
    setSending(true);
    setConfirm(false);
    try {
      setStatus(await api<Status>("/server-backup", {generation: status.report.generation}, "POST"));
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      sequence.current++;
      pending.current = false;
      setSending(false);
    }
  }
  const ready = status?.configured && status.online && !status.requested && !status.report.full.running && !sending;
  return <>
    <section className="panel form-panel">
      <h2>{tr("Sicherung auf deinem Gerät")}</h2>
      {error && <p role="alert" className="error">{error}</p>}
      {!status && !error && <p role="status">{tr("Sicherungsstand wird geladen …")}</p>}
      {status && !status.configured && <>
        <p>{tr("Noch kein Sicherungsgerät verbunden. Eine bereits außerhalb von Lumen eingerichtete Sicherung kann weiterlaufen.")}</p>
        <details><summary>{tr("Sicherungsgerät verbinden")}</summary>
          <p>{tr("Wähle einen eigenen Rechner oder Netzwerkspeicher für die verschlüsselte Sicherung. Die Serververwaltung verbindet den dort eingerichteten Sicherungsdienst einmal mit Lumen.")}</p>
          <a href={guide} download={tr("Lumen-Serversicherung.md")}>{tr("Einrichtungsanleitung herunterladen")}</a>
        </details>
      </>}
      {status?.configured && <>
        <p>{status.report.device}</p>
        {!status.online && <p role="status">{tr("Das Sicherungsgerät antwortet nicht. Letzte Meldung")} · {date(status.report.observed)}</p>}
        <JobStatus title={tr("Vollständige Serversicherung")} job={status.report.full} online={status.online} />
        {status.report.database && <JobStatus title={tr("Nur die Datenbank")} job={status.report.database} online={status.online} />}
        {status.requested && <p role="status">{tr("Start angefragt. Die Bestätigung des Sicherungsgeräts steht aus.")}</p>}
        {status.report.start_failed && <p role="alert">{tr("Das Sicherungsgerät konnte den Start nicht bestätigen. Prüfe dort den letzten Lauf.")}</p>}
        {confirm && ready ? <div role="group" aria-label={tr("Sicherung starten")}>
          <p>{tr("Während der Vollsicherung kann der Server vorübergehend nicht erreichbar sein. Jetzt starten?")}</p>
          <div className="inline-actions">
            <button className="primary" onClick={() => void start()}>{tr("Sicherung starten")}</button>
            <button className="secondary" onClick={() => setConfirm(false)}>{tr("Abbrechen")}</button>
          </div>
        </div> : <div className="inline-actions"><button className="primary" disabled={!ready} onClick={() => setConfirm(true)}>{tr("Jetzt sichern")}</button></div>}
      </>}
    </section>
    <section className="panel form-panel">
      <h2>{tr("Auf einem leeren Server zurückholen")}</h2>
      <p>{tr("Du brauchst das Sicherungsgerät, den gewünschten Stand und den Notfallschlüssel. Bewahre eine Kopie des Schlüssels getrennt vom Server und vom Sicherungsgerät auf.")}</p>
      <details><summary>{tr("Schritte zum Zurückholen")}</summary>
        <ol>
          <li>{tr("Stelle einen neuen, leeren Server bereit. Lass den bisherigen Server und seine Daten unangetastet.")}</li>
          <li>{tr("Öffne das Wiederherstellungswerkzeug deiner Installation auf dem neuen Rechner. Wähle die Vollsicherung und halte den Notfallschlüssel bereit. Ein Datenbankstand allein enthält keine Dateien oder Fotos.")}</li>
          <li>{tr("Prüfe Datenbank, Dateien, Fotos und externe Speicherziele. Schalte den bisherigen Server ab, bevor der neue dessen Adresse und Aufgaben übernimmt.")}</li>
        </ol>
        <p>{tr("Bei einer Quellcode-Installation mit Docker Compose stehen die Befehle in der Anleitung. Für Containerpakete und Cluster brauchst du den Rückweg des dort eingerichteten Sicherungsdienstes.")}</p>
        <a href={guide} download={tr("Lumen-Serversicherung.md")}>{tr("Anleitung für den Notfall herunterladen")}</a>
      </details>
    </section>
  </>;
}
