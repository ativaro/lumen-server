import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Settings = { enabled: boolean; learn: boolean; solutions: boolean; automatic: boolean; revision: number };
const fields = [
  ["enabled", "Gedächtnis verwenden"],
  ["learn", "Aus Gesprächen lernen"],
  ["solutions", "Bestätigte Lösungen wiederverwenden"],
  ["automatic", "Gelernte Erinnerungen automatisch übernehmen"],
] as const;

export function MemoryPreferences() {
  const [value, setValue] = useState<Settings | null>(null);
  const [saved, setSaved] = useState<Settings | null>(null);
  const [learning, setLearning] = useState("idle");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    api<Settings>("/memory/preferences").then(data => { if (active) { setValue(data); setSaved(data); } })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, []);
  useEffect(() => {
    let active = true;
    const refresh = () => api<{state: string}>("/memory/learning-status").then(data => { if (active) setLearning(data.state); }).catch(() => { if (active) setLearning("unavailable"); });
    refresh(); const timer = setInterval(refresh, 10000);
    return () => { active = false; clearInterval(timer); };
  }, []);
  async function save() {
    setBusy(true); setError("");
    try {
      const next = await api<Settings>("/memory/preferences", value, "PUT");
      setValue(next); setSaved(next);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <details className="knowledge-memory-resources">
    <summary>{tr("Lernen & Freigaben")}</summary>
    <p>{tr("Lernen gilt für deine persönlichen Gespräche. Das Modell prüft deine Nachricht und die vorherige Antwort auf dauerhafte Aussagen. Synchronisieren ändert diese Freigaben nicht.")}</p>
    <p role="status">{tr(({idle: "Noch kein Lernlauf", running: "Lumen prüft deine Aussage …", completed: "Letzter Lernlauf abgeschlossen", failed: "Lernen zuletzt nicht möglich · nichts automatisch wiederholt", unavailable: "Lernstatus derzeit nicht erreichbar"} as Record<string, string>)[learning] ?? "Noch kein Lernlauf")}</p>
    {error && <p role="alert">{error}</p>}
    {value && <fieldset disabled={busy} style={{ border: 0, padding: 0 }}>
      {fields.map(([key, title]) => <label key={key} className="check" style={{ margin: "10px 0" }}>
        <input type="checkbox" checked={value[key]} disabled={key !== "enabled" && !value.enabled}
          onChange={e => setValue({ ...value, [key]: e.target.checked })} />{tr(title)}
      </label>)}
      <p>{tr("Ohne automatische Übernahme erscheinen Lernvorschläge beim jeweiligen Auftrag. Manuelle Einträge werden nicht automatisch überschrieben. Lösungen erlauben keine automatische Ausführung.")}</p>
      <button onClick={save} disabled={JSON.stringify(saved) === JSON.stringify(value)}>{tr("Speichern")}</button>
    </fieldset>}
  </details>;
}
