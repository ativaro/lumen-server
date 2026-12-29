import { useEffect, useRef, useState } from "react";
import { Check, ChevronLeft, RefreshCw } from "lucide-react";
import { api } from "./api";
import { DeviceSetupLink } from "./device-setup";
import { Devices } from "./devices";
import { LanguageSwitch, tr } from "./i18n";
import { LumenHalo } from "./lumen-halo";
import { ProviderSetup, works } from "./provider-setup";
import { StorageSettings, type Storage } from "./storage";
import "./installation-setup.css";

type Progress = { step: number; completed: boolean; revision: number };
const steps = ["Deine KI", "Dein Speicher", "Deine Geräte"];
export function InstallationSetup({ done }: { done: () => void }) {
  const [progress, setProgress] = useState<Progress | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [verified, setVerified] = useState(false);
  // What the server knows of the steps behind: a step that was passed without doing it keeps its number.
  const [made, setMade] = useState([false, false]);
  const title = useRef<HTMLHeadingElement>(null);
  async function load() {
    try {
      const next = await api<Progress>("/installation");
      setProgress(next); setError("");
      if (next.completed) done();
    }
    catch (e) { setError((e as Error).message); }
  }
  useEffect(() => { void load(); }, []);
  useEffect(() => { if (progress) title.current?.focus(); }, [progress?.step]);
  useEffect(() => {
    if (!progress?.step) return;
    void Promise.all([api<Parameters<typeof works>[0]>("/provider"), api<Storage>("/storage")])
      .then(([ai, storage]) => setMade([works(ai), storage.targets.some(t => t.kind === "filesystem" || t.kind === "s3")]))
      .catch(() => {});
  }, [progress?.step]);
  async function advance(step: number, complete = false) {
    if (!progress || busy) return;
    setBusy(true); setError("");
    try {
      const next = await api<Progress>("/installation", { revision: progress.revision, step, complete }, "PUT");
      setProgress(next);
      if (next.completed) done();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <main className="panorama installation-setup">
    <header><div className="installation-brand"><LumenHalo size={36}/><span>Lumen Server</span></div><LanguageSwitch/></header>
    <div className="installation-layout">
      <aside aria-label={tr("Einrichtungsschritte")}>
        <span className="eyebrow">{tr("DEIN LUMEN. DEIN SERVER.")}</span>
        <h1>{tr("Einrichten und loslegen.")}</h1>
        <p>{tr("Dein Administratorkonto ist bereit. Verbinde jetzt, was du verwenden möchtest.")}</p>
        <DeviceSetupLink />
        <ol>{steps.map((label, i) => <li key={label} aria-current={progress?.step === i ? "step" : undefined}><span>{progress && progress.step > i && made[i] ? <Check size={16}/> : i + 1}</span>{tr(label)}</li>)}</ol>
        <p className="muted">{tr("Du kannst jeden Schritt später in den Einstellungen ergänzen. Dein Fortschritt bleibt auf diesem Server gespeichert.")}</p>
      </aside>
      <section className="installation-body" aria-busy={busy}>
        {error && <div className="installation-error" role="alert"><p>{error}</p><button className="secondary" onClick={() => void load()} disabled={busy}><RefreshCw size={16}/>{tr("Stand neu laden")}</button></div>}
        {!progress ? <p role="status">{tr("Einrichtung wird geladen …")}</p> : <>
          <h2 ref={title} tabIndex={-1}>{tr(steps[progress.step])}</h2>
          {progress.step === 0 && <ProviderSetup admin onVerified={setVerified}/>}
          {progress.step === 1 && <><p>{tr("Zusätzliche Laufwerke, NAS oder S3 verbinden. Das geht auch später: Ohne eigenes Ziel liegen Fotos und Tresore auf dem normalen Speicher des Servers. Nur Sicherungen brauchen ein zusätzliches Ziel.")}</p><StorageSettings/></>}
          {progress.step === 2 && <><p>{tr("Geräte sind optional. Du prüfst und bestätigst die Rechte für jedes Gerät selbst.")}</p><Devices action={async fn => { try { await fn(); } catch (e) { setError((e as Error).message); } }}/></>}
          <footer>
            <button className="secondary" disabled={busy || progress.step === 0} onClick={() => void advance(progress.step - 1)}><ChevronLeft size={16}/>{tr("Zurück")}</button>
            <div>{progress.step < 2 && <button className="text-button" disabled={busy} onClick={() => void advance(progress.step + 1)}>{tr("Später einrichten")}</button>}
              <button className="primary" disabled={busy || (progress.step === 0 && !verified)} onClick={() => void advance(Math.min(2, progress.step + 1), progress.step === 2)}>{tr(busy ? "Wird gespeichert …" : progress.step === 2 ? "Lumen öffnen" : "Weiter")}</button>
            </div>
          </footer>
        </>}
      </section>
    </div>
  </main>;
}
