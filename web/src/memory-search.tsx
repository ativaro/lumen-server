import { useEffect, useState } from "react";
import { api } from "./api";
import about from "../../server/lumen_about.json";
import { tr } from "./i18n";

export function MemorySearchStatus() {
  const [mode, setMode] = useState("loading");
  useEffect(() => {
    let active = true, pending = false;
    const load = async () => {
      if (pending || document.hidden) return;
      pending = true;
      try {
        const state = await api<{ mode: string }>("/memory/search-status");
        if (active) setMode(state.mode);
      } catch {
        if (active) setMode("unknown");
      } finally { pending = false; }
    };
    setMode("loading");
    void load();
    const timer = setInterval(load, 5000);
    return () => { active = false; clearInterval(timer); };
  }, []);
  const labels: Record<string, string> = about.search_modes;
  return <aside className="knowledge-memory-resources" aria-label={tr("Ressourcen des Gedächtnisses")}>
    <strong>{tr("Lokale Bedeutungssuche")}</strong>
    <p>{tr("Das Suchmodell benötigt dauerhaft ca. 500 MiB RAM, gemeinsam für alle Nutzer. Unterstützte Serverpakete enthalten bereits ca. 128 MB Modelldaten plus Laufzeitpakete. Ohne verfügbares Modell bleibt die Textsuche erhalten.")}</p>
    <small role="status">{tr(labels[mode] ?? labels.unknown)}</small>
  </aside>;
}
