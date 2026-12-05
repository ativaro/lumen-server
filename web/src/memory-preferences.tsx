import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Settings = {
  enabled: boolean;
  learn: boolean;
  solutions: boolean;
  automatic: boolean;
  revision: number;
};
type Learning = { state: string; saved?: number; pending?: number; task_id?: string };
const fields = [
  ["enabled", "Gedächtnis verwenden"],
  ["learn", "Aus Gesprächen lernen"],
  ["solutions", "Anleitungen vorschlagen und wiederverwenden"],
  ["automatic", "Gelernte Erinnerungen automatisch übernehmen"],
] as const;

export function MemoryPreferences({
  expanded = false,
  onDirty,
}: {
  expanded?: boolean;
  onDirty?: (dirty: boolean) => void;
}) {
  const [value, setValue] = useState<Settings | null>(null);
  const [saved, setSaved] = useState<Settings | null>(null);
  const [notice, setNotice] = useState("");
  const [learning, setLearning] = useState<Learning>({ state: "idle" });
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    api<Settings>("/memory/preferences")
      .then((data) => {
        if (active) {
          setValue(data);
          setSaved(data);
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, []);
  useEffect(() => {
    let active = true;
    const refresh = () =>
      api<Learning>("/memory/learning-status")
        .then((data) => {
          if (active) setLearning(data);
        })
        .catch(() => {
          if (active) setLearning({ state: "unavailable" });
        });
    refresh();
    const timer = setInterval(refresh, 10000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);
  const dirty = JSON.stringify(saved) !== JSON.stringify(value);
  useEffect(() => {
    onDirty?.(dirty || busy);
    const leave = (event: BeforeUnloadEvent) => {
      if (dirty || busy) event.preventDefault();
    };
    window.addEventListener("beforeunload", leave);
    return () => {
      onDirty?.(false);
      window.removeEventListener("beforeunload", leave);
    };
  }, [dirty, busy, onDirty]);
  async function save() {
    setBusy(true);
    setError("");
    try {
      const next = await api<Settings>("/memory/preferences", value, "PUT");
      setValue(next);
      setSaved(next);
      setNotice(tr("Gespeichert."));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <details
      className="knowledge-memory-resources"
      open={expanded || undefined}
    >
      <summary>{tr("Lernen & Freigaben")}</summary>
      <p>
        {tr(
          expanded
            ? "Hilfreiche Informationen aus deinen Gesprächen für spätere Antworten behalten."
            : "Lernen gilt für deine persönlichen Gespräche. Das Modell prüft deine Nachricht und die vorherige Antwort auf dauerhafte Aussagen. Synchronisieren ändert diese Freigaben nicht.",
        )}
      </p>
      <p role="status">
        {tr(
          (
            {
              idle: "Noch kein Lernlauf",
              queued: "Lernprüfung wartet auf dem Server",
              running: "Lumen prüft deine Aussage …",
              skipped: "Lernprüfung übersprungen · nichts übernommen",
              completed: "Geprüft · keine neue Erinnerung übernommen",
              done: "Letzter Lernlauf abgeschlossen",
              failed:
                "Lernen zuletzt nicht möglich · nichts automatisch wiederholt",
              unavailable: "Lernstatus derzeit nicht erreichbar",
            } as Record<string, string>
          )[learning.state === "completed" && ((learning.saved ?? 0) + (learning.pending ?? 0)) > 0 ? "done" : learning.state] ?? "Lernstatus derzeit nicht erreichbar",
        )}
        {!!learning.saved && <> · {learning.saved} {tr("Erinnerungen übernommen")}</>}
        {!!learning.pending && <> · {learning.pending} {tr("Vorschläge warten auf Prüfung")}</>}
      </p>
      {learning.task_id && <a href={"/?task=" + learning.task_id}>{tr("Gespräch und Lernvorschläge öffnen")}</a>}
      {expanded && <p><a href="/?app=memory">{tr("Erinnerungen prüfen")}</a></p>}
      {error && <p role="alert">{error}</p>}
      {value && (
        <fieldset disabled={busy} style={{ border: 0, padding: 0 }}>
          <label className="check" style={{ margin: "10px 0" }}>
            <input type="checkbox" checked={value.enabled && value.learn}
              onChange={e => { setValue({...value, enabled: e.target.checked || value.enabled, learn: e.target.checked}); setNotice(""); }} />
            {tr("Lumen lernt mich kennen")}
          </label>
          <details><summary>{tr("Einzelne Freigaben anpassen")}</summary>
          {fields.map(([key, title]) => (
            <label key={key} className="check" style={{ margin: "10px 0" }}>
              <input
                type="checkbox"
                checked={value[key]}
                disabled={key !== "enabled" && !value.enabled}
                onChange={(e) => {
                  setValue({ ...value, [key]: e.target.checked });
                  setNotice("");
                }}
              />
              {tr(title)}
            </label>
          ))}
          </details>
          {expanded ? (
            <details className="memory-explanation">
              <summary>{tr("Details zu Lernen und Freigaben")}</summary>
              <p>
                {tr(
                  "Lernen gilt für deine persönlichen Gespräche. Das Modell prüft deine Nachricht und die vorherige Antwort auf dauerhafte Aussagen. Synchronisieren ändert diese Freigaben nicht.",
                )}
              </p>
              <p>
                {tr(
                  "Ohne automatische Übernahme erscheinen Lernvorschläge beim jeweiligen Auftrag. Manuelle Einträge werden nicht automatisch überschrieben. Anleitungen gelten erst, wenn du sie erlaubst, und erlauben keine automatische Ausführung.",
                )}
              </p>
            </details>
          ) : (
            <p>
              {tr(
                "Ohne automatische Übernahme erscheinen Lernvorschläge beim jeweiligen Auftrag. Manuelle Einträge werden nicht automatisch überschrieben. Anleitungen gelten erst, wenn du sie erlaubst, und erlauben keine automatische Ausführung.",
              )}
            </p>
          )}
          <div className="memory-save-actions">
            {notice && <span role="status">{notice}</span>}
            {expanded && (
              <button
                className="secondary"
                onClick={() => {
                  setValue(saved);
                  setError("");
                  setNotice("");
                }}
                disabled={!dirty}
              >
                {tr("Verwerfen")}
              </button>
            )}
            <button className="primary" onClick={save} disabled={!dirty}>
              {tr("Speichern")}
            </button>
          </div>
        </fieldset>
      )}
    </details>
  );
}
