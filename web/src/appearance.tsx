import { useEffect, useState } from "react";
import { tr } from "./i18n";
import "./appearance.css";

export const themes = [["glass", "Glas"], ["graphite", "Graphit"], ["atelier", "Atelier"], ["midnight", "Mitternacht"]] as const;
type Theme = typeof themes[number][0];
const key = "lumen-appearance";
function read(): Theme {
  try {
    const value = localStorage.getItem(key);
    if (themes.some(([id]) => id === value)) return value as Theme;
  } catch { /* A restricted browser still has a usable default. */ }
  return "graphite";
}
function apply(theme: Theme) { document.documentElement.dataset.theme = theme; }
apply(read());

export function AppearanceChoice() {
  const [theme, setTheme] = useState(read);
  useEffect(() => {
    const changed = () => { const value = read(); apply(value); setTheme(value); };
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, []);
  return <label className="settings-row"><span><strong>{tr("Darstellung")}</strong><small>Panorama</small></span>
    <select aria-label={tr("Darstellung")} value={theme} onChange={event => {
      const value = event.target.value as Theme;
      apply(value); setTheme(value);
      try { localStorage.setItem(key, value); } catch { /* Retain the choice for this page. */ }
    }}>{themes.map(([id, name]) => <option key={id} value={id}>{tr(name)}</option>)}</select>
  </label>;
}
