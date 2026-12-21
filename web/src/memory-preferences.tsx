import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Settings = {
  enabled: boolean;
  learn: boolean;
  solutions: boolean;
  revision: number;
};
const fields = [
  ["enabled", "Gedächtnis verwenden"],
  ["learn", "Aus Gesprächen lernen"],
  ["solutions", "Anleitungen speichern und wiederverwenden"],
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
    if (!value) return;
    setBusy(true);
    setError("");
    try {
      const { enabled, learn, solutions, revision } = value;
      const next = await api<Settings>("/memory/preferences", { enabled, learn, solutions, revision }, "PUT");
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
      <p>{tr("Wenn Lernen aktiviert ist, kann Lumen neue Gedächtnis-Einträge direkt speichern. Unter der Antwort kannst du die Änderung zurücknehmen.")}</p>
      {expanded && <p><a href="/?app=memory">{tr("Gedächtnis-Einträge prüfen")}</a></p>}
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
          <details className="memory-explanation" open={!expanded || undefined}>
            <summary>{tr("Details zu Lernen und Freigaben")}</summary>
            <p>
              {tr(
                "Lumen kann sich merken, was du über dich sagst und was dir auf Dauer wichtig ist. Ist nur das Lernen aus, kannst du Lumen weiterhin ausdrücklich bitten, sich etwas zu merken.",
              )}
            </p>
            <p>{tr("Unter „Gedächtnis-Einträge prüfen“ kannst du offene Vorschläge erlauben oder ablehnen. Eine gespeicherte Anleitung gibt Lumen keine Erlaubnis, ihre Schritte auszuführen.")}</p>
          </details>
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
