import { useSyncExternalStore } from "react";
type Language = "de" | "en";
let language: Language = "de";
try {
  language = localStorage.getItem("lumen-language") === "en" ? "en" : "de";
} catch {}
// The English texts are a file of their own, fetched only when English is wanted.
let english: Record<string, string> | undefined;
async function loadEnglish() {
  try {
    english ??= (await import("./en.json")).default as Record<string, string>;
  } catch {} // Out of reach (offline, replaced by a newer build): the German source texts stay.
}
// What the switch shows; the texts follow as soon as they are there.
let chosen = language;
// Pages draw after this, so no German flashes up first. A tr() at import time would run too early and stay German.
export const textsReady =
  language === "en"
    ? loadEnglish().then(() => {
        if (!english) document.documentElement.lang = language = chosen = "de";
      })
    : Promise.resolve();
const listeners = new Set<() => void>();
function subscribe(callback: () => void) {
  listeners.add(callback);
  return () => {
    listeners.delete(callback);
  };
}
export function useLanguage() {
  return useSyncExternalStore(subscribe, () => language);
}
export function locale() {
  return language === "de" ? "de-CH" : "en-GB";
}
export function tr(text: string | undefined) {
  if (!text) return "";
  if (language === "de") return text;
  const key = text.trim();
  const translated = english?.[key];
  return translated ? text.replace(key, translated) : text;
}
export async function choose(value: Language, publish = true) {
  chosen = value;
  try {
    localStorage.setItem("lumen-language", value);
  } catch {}
  for (const notify of listeners) notify();
  if (publish) window.dispatchEvent(new CustomEvent("lumen-language-change", { detail: value }));
  if (value === "en") await loadEnglish();
  if (chosen !== value) return; // chosen anew while loading
  if (value === "en" && !english) chosen = language;
  else document.documentElement.lang = language = value;
  for (const notify of listeners) notify();
}
export function LanguageSwitch() {
  const value = useSyncExternalStore(subscribe, () => chosen);
  return (
    <select
      className="language-switch"
      aria-label="Sprache / Language"
      value={value}
      onChange={(e) => choose(e.target.value as Language)}
    >
      <option value="de">Deutsch</option>
      <option value="en">English</option>
    </select>
  );
}
document.documentElement.lang = language;
