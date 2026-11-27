import { useEffect, useState } from "react";
import { api } from "./api";
import about from "../../server/lumen_about.json";
import { tr } from "./i18n";

export function MemorySearchStatus() {
  const [mode, setMode] = useState("loading");
  const [canInstall, setCanInstall] = useState(false);
  const [installing, setInstalling] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true, pending = false;
    const load = async () => {
      if (pending || document.hidden) return;
      pending = true;
      try {
        const state = await api<{ mode: string; can_install: boolean }>("/memory/search-status");
        if (active) { setMode(state.mode); setCanInstall(state.can_install); }
      } catch {
        if (active) setMode("unknown");
      } finally { pending = false; }
    };
    setMode("loading");
    setCanInstall(false);
    void load();
    const timer = setInterval(load, 5000);
    return () => { active = false; clearInterval(timer); };
  }, []);
  const labels: Record<string, string> = about.search_modes;
  async function install() {
    setInstalling(true); setError("");
    try {
      await api("/memory/search-setup", {});
      setMode("ready");
    } catch (e) { setError(e instanceof Error ? e.message : tr("Einrichtung fehlgeschlagen.")); }
    finally { setInstalling(false); }
  }
  return <aside className="knowledge-memory-resources" aria-label={tr("Ressourcen des Gedächtnisses")}>
    <strong>{tr("Lokale Bedeutungssuche")}</strong>
    <p>{tr("Das Suchmodell benötigt dauerhaft ca. 500 MiB RAM, gemeinsam für alle Nutzer. Unterstützte Serverpakete enthalten bereits ca. 128 MB Modelldaten plus Laufzeitpakete. Ohne verfügbares Modell bleibt die Textsuche erhalten.")}</p>
    <small role="status">{tr(labels[mode] ?? labels.unknown)}</small>
    {canInstall && mode === "not_installed" && <>
      <p>{tr("Mindestens 1 GiB freier Speicher für die Einrichtung. Die Installation ändert keine Gedächtnisfreigaben.")}</p>
      <button disabled={installing} onClick={() => void install()}>{tr(installing ? "Bedeutungssuche wird eingerichtet …" : "Bedeutungssuche einrichten · ca. 128 MB Modell")}</button>
    </>}
    {error && <p role="alert">{error}</p>}
  </aside>;
}
