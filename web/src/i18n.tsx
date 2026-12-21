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
export function tr(text: string | undefined): string {
  if (!text) return "";
  if (language === "de") return text;
  const key = text.trim();
  const translated = english?.[key] || filled(key);
  // A function, so that "$" in a name or an amount stays what it is.
  return translated ? text.replace(key, () => translated) : text;
}
/** The text of a task. Behind a button Lumen writes it itself, always a long one; anything shorter is the person's. */
export const order = (text: string) => (text?.length > 60 ? tr(text) : text);
/** The two storage places Lumen brings along have names of its own; every other name is the person's. */
export const storageName = (name: string) => (name === "Lokaler Dateispeicher" || name === "Lokaler Sicherungsspeicher" ? tr(name) : name);
// A text with changing parts, as the server writes it: the key „Ordner „{0}“ fehlt.“ matches any name. In the English
// text {0} is what stood there, {t0} the same translated (for a part that is itself a text of the program), {l0} a
// list of such texts, {o0} the person's own words joined by „oder“ and {d0} a date as the program writes it
// (TT.MM.JJJJ, with „um HH:MM“ after it or not) in the way of this language. The server reads them the same way (english.rs).
let patterns: { match: RegExp; parts: string[]; value: string; weak: boolean; weight: number }[] | undefined;
function filled(key: string) {
  if (!english) return;
  patterns ??= Object.entries(english)
    .filter(([german]) => /\{\d+\}/.test(german))
    .map(([german, value]) => {
      const pieces = german.split(/\{(\d+)\}/);
      const fixed = pieces.filter((_, i) => i % 2 === 0);
      return {
        match: new RegExp("^" + fixed.map(part => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("([\\s\\S]*?)") + "$"),
        parts: pieces.filter((_, i) => i % 2 === 1),
        value,
        weak: fixed.join("").replace(/[^\p{L}]/gu, "").length < 8,
        weight: fixed.join("").length,
      };
    })
    .sort((a, b) => b.weight - a.weight);
  for (const { match, parts, value, weak } of patterns) {
    const found = match.exec(key);
    if (!found) continue;
    const part = (number: string) => found[parts.indexOf(number) + 1];
    // With hardly any fixed words, a person's own text could look the same. Then a gap takes only a number, or, where
    // the English text asks for {t…}, a text the program is known to write.
    const program = [...value.matchAll(/\{t(\d+)\}/g)].map(m => m[1]);
    if (weak && !parts.every(number => /^\d[\d.,’' ]*$/.test(part(number)) || (program.length > 0 && (!program.includes(number) || tr(part(number)) !== part(number))))) continue;
    return value.replace(/\{([tlod]?)(\d+)\}/g, (all, how, number) =>
      !parts.includes(number) ? all
      : how === "t" ? tr(part(number))
      : how === "l" ? part(number).split(", ").map(tr).join(", ")
      : how === "o" ? part(number).replaceAll(" oder ", " or ")
      : how === "d" ? dated(part(number))
      : part(number));
  }
}
/** A date the program wrote as TT.MM.JJJJ, optionally followed by „um HH:MM“ or „, HH:MM“ (the time a request lapses), as this
 *  language writes dates; anything else as it is. */
export function dated(text: string) {
  const [, day, month, year, time] = /^(\d{2})\.(\d{2})\.(\d{4})(?:(?: um |, )(\d{2}:\d{2}))?$/.exec(text) ?? [];
  const at = new Date(Date.UTC(+year, +month - 1, +day));
  if (!year || at.getUTCDate() !== +day) return text;
  return at.toLocaleDateString(locale(), { dateStyle: "medium", timeZone: "UTC" }) + (time ? " at " + time : "");
}
// Pages the server writes itself (the return from a sign-in elsewhere) read the choice from this cookie.
function remember(value: Language) {
  document.cookie = `lumen-language=${value}; path=/; max-age=31536000; samesite=lax`;
}
export async function choose(value: Language, publish = true) {
  chosen = value;
  try {
    localStorage.setItem("lumen-language", value);
    remember(value);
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
if (language === "en")
  try {
    remember(language);
  } catch {}
