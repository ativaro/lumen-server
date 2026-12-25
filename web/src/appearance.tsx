import { useEffect, useState } from "react";
import { tr } from "./i18n";
import { isDesktopPresentation, isMobilePresentation } from "./app-routes";
import "./appearance.css";

export const themes = [["glass", "Glas"], ["graphite", "Graphit"], ["atelier", "Atelier"], ["midnight", "Mitternacht"]] as const;
type Theme = typeof themes[number][0];
const key = "lumen-appearance";
const desktopWindow = window as Window & { __lumenDesktopTheme?: unknown };
function isTheme(value: unknown): value is Theme {
  return typeof value === "string" && themes.some(([id]) => id === value);
}
function desktopTheme(): Theme | undefined {
  const value = desktopWindow.__lumenDesktopTheme;
  return isDesktopPresentation() && isTheme(value) ? value : undefined;
}
function stored(): Theme {
  try {
    const value = localStorage.getItem(key);
    if (isTheme(value)) return value;
  } catch { /* A restricted browser still has a usable default. */ }
  return "graphite";
}
function read(): Theme {
  const mobile = document.documentElement.dataset.theme;
  return desktopTheme() ?? (isMobilePresentation() && isTheme(mobile) ? mobile : stored());
}
function apply(theme: Theme) {
  document.documentElement.dataset.theme = theme;
  // The bar of the installed app, and of a phone's browser, takes the theme's window colour.
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", getComputedStyle(document.documentElement).getPropertyValue("--window").trim());
}
apply(read());
function acceptsDesktopTheme() {
  return isDesktopPresentation() && (!Object.hasOwn(window, "__lumenDesktopTheme") || isTheme(desktopWindow.__lumenDesktopTheme));
}
window.addEventListener("lumen-desktop-theme", () => { if (acceptsDesktopTheme()) apply(read()); });

export function AppearanceChoice() {
  const [theme, setTheme] = useState(read);
  useEffect(() => {
    const changed = (event: Event) => {
      if (event.type === "lumen-desktop-theme" && !acceptsDesktopTheme()) return;
      const value = read(); apply(value); setTheme(value);
    };
    window.addEventListener("storage", changed);
    window.addEventListener("lumen-desktop-theme", changed);
    return () => {
      window.removeEventListener("storage", changed);
      window.removeEventListener("lumen-desktop-theme", changed);
    };
  }, []);
  return <label className="settings-row"><span><strong>{tr("Darstellung")}</strong><small>Panorama</small></span>
    <select aria-label={tr("Darstellung")} value={theme} disabled={desktopTheme() !== undefined} onChange={event => {
      if (desktopTheme() !== undefined) return;
      const value = event.target.value as Theme;
      apply(value); setTheme(value);
      try { localStorage.setItem(key, value); } catch { /* Retain the choice for this page. */ }
    }}>{themes.map(([id, name]) => <option key={id} value={id}>{tr(name)}</option>)}</select>
  </label>;
}
