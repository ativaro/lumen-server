import { Fragment, useSyncExternalStore, type ReactNode } from "react";
type Language = "de" | "en";
export const browserLanguage = /^de(?:-|$)/i.test(navigator.language) ? "de" : "en";
let language: Language = browserLanguage;
let deviceOwner = "";
try {
  const saved = localStorage.getItem("lumen-language");
  if (saved === "de" || saved === "en") language = saved;
  deviceOwner = localStorage.getItem("lumen-language-owner") || "";
} catch {}
let deviceLanguage = language;
// The English texts are a file of their own, fetched only when English is wanted.
let english: Record<string, string> | undefined;
async function loadEnglish() {
  try {
    english ??= (await import("./en.json")).default as Record<string, string>;
  } catch {} // Out of reach (offline, replaced by a newer build): the German source texts stay.
}
// What the switch shows; the texts follow as soon as they are there.
let chosen = language;
// Losing a translation file can change the text we can show, never the account preference.
export const preferredLanguage = () => chosen;
// Pages draw after this, so no German flashes up first. A tr() at import time would run too early and stay German.
export const textsReady =
  language === "en"
    ? loadEnglish().then(() => {
        if (!english) document.documentElement.lang = language = "de";
      })
    : Promise.resolve();
const listeners = new Set<() => void>();
function subscribe(callback: () => void) {
  listeners.add(callback);
  return () => {
    listeners.delete(callback);
  };
}
export const uiLanguage = () => language;
export function useLanguage() {
  return useSyncExternalStore(subscribe, uiLanguage);
}
export function locale() {
  return navigator.language;
}
export function counted(value: number, one: string, many: string) {
  const number = value.toLocaleString(locale()), words = tr(many);
  return value === 1 ? tr(one) : words.includes("{0}") ? words.replace("{0}", number) : number + " " + words;
}
export function decimal(value: number, digits: number) {
  return value.toLocaleString(locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
export function tr(text: string | undefined): string {
  if (!text) return "";
  if (language === "de" && !/\d{2}\.\d{2}\.\d{4}/.test(text)) return text;
  const key = text.trim();
  const translated = (language === "en" && english?.[key]) || filled(key);
  // A function, so that "$" in a name or an amount stays what it is.
  return translated ? text.replace(key, () => translated) : text;
}
/** One sentence with named gaps ({wann}, {inhalt} …) for what is not text, a button or a link: the translation puts
 *  them in the order of its language. Named, so that no translation pattern of `tr` ever matches them. */
export const gapped = (text: string, gaps: Record<string, ReactNode>) =>
  text.split(/\{(\w+)\}/).map((part, at) => <Fragment key={at}>{at % 2 ? gaps[part] : part}</Fragment>);
/** A text of several lines, each one the program writes (a step done in part names each thing on a line): translated line
 *  by line, as one text of many lines would take for ever. */
export const trLines = (text: string | undefined) => text?.split("\n").map(tr).join("\n") ?? "";
/** The text of a task. Behind a button Lumen writes it itself, always a long one; anything shorter is the person's. A
 *  question asked from a chat carries the chat's id for Lumen (`lumenPrompt`): she is not shown it. */
export const order = (text: string) => (text?.length > 60 ? tr(text) : text)?.replace(/ \((?:Chat-Kennung|chat ID) [0-9a-f-]{36}\)/, "");
/** The two storage places Lumen brings along have names of its own; every other name is the person's. */
export const storageName = (name: string) => (name === "Lokaler Dateispeicher" || name === "Lokaler Sicherungsspeicher" ? tr(name) : name);
// A text with changing parts, as the server writes it: the key „Ordner „{0}“ fehlt.“ matches any name. In the English
// text {0} is what stood there, {t0} the same translated (for a part that is itself a text of the program), {l0} a
// list of such texts, {o0} the person's own words joined by „oder“, {u0} names the program joined with „und“ (also cut
// short, „a, b und 22 weitere“) and {d0} a date as the program writes it (TT.MM.JJJJ, with „um HH:MM“ after it or not)
// in the way of this language. The server reads them the same way (english.rs).
declare const __LUMEN_REGIONAL__: Record<string, string>;
type Pattern = { fixed: string[]; parts: string[]; value: string; weak: boolean; weight: number };
const patterns: Partial<Record<Language, Pattern[]>> = {};
/** What stands in the gaps, if the key has the pattern's fixed parts in their order (`gaps` in english.rs). Each part is
 *  looked for once: a regular expression would go back through a long text again and again for a part it does not have,
 *  and hold the page for as long. */
function gaps(fixed: string[], key: string) {
  const end = key.length - fixed[fixed.length - 1].length;
  if (!key.startsWith(fixed[0]) || !key.endsWith(fixed[fixed.length - 1])) return;
  let from = fixed[0].length;
  const found: string[] = [];
  for (const part of fixed.slice(1, -1)) {
    const at = key.indexOf(part, from);
    if (at < 0) return;
    found.push(key.slice(from, at));
    from = at + part.length;
  }
  if (from > end) return;
  found.push(key.slice(from, end));
  return found;
}
function filled(key: string) {
  const templates = language === "en" ? english : typeof __LUMEN_REGIONAL__ === "undefined" ? undefined : __LUMEN_REGIONAL__;
  if (!templates) return;
  const entries = patterns[language] ??= Object.entries(templates)
    .filter(([german]) => /\{\d+\}/.test(german))
    .map(([german, value]) => {
      const pieces = german.split(/\{(\d+)\}/);
      const fixed = pieces.filter((_, i) => i % 2 === 0);
      return {
        fixed,
        parts: pieces.filter((_, i) => i % 2 === 1),
        value,
        weak: fixed.join("").replace(/[^\p{L}]/gu, "").length < 8,
        weight: fixed.join("").length,
      };
    })
    .sort((a, b) => b.weight - a.weight);
  for (const { fixed, parts, value, weak } of entries) {
    const found = gaps(fixed, key);
    if (!found) continue;
    const part = (number: string) => found[parts.indexOf(number)];
    // With hardly any fixed words, a person's own text could look the same. Then a gap takes only a number, or, where
    // the English text asks for {t…}, a text the program is known to write.
    const program = [...value.matchAll(/\{t(\d+)\}/g)].map(m => m[1]);
    if (weak && !parts.every(number => /^\d[\d.,’' ]*$/.test(part(number)) || (program.length > 0 && (!program.includes(number) || tr(part(number)) !== part(number))))) continue;
    return value.replace(/\{([tloud]?)(\d+)\}/g, (all, how, number) =>
      !parts.includes(number) ? all
      : how === "t" ? tr(part(number))
      : how === "l" ? part(number).split(", ").map(tr).join(", ")
      : how === "o" ? part(number).replaceAll(" oder ", " or ")
      : how === "u" ? part(number).replace(/ und (?:(\d+) weitere$|(?![\s\S]* und ))/, (_, more) => (more ? ` and ${more} more` : " and "))
      : how === "d" ? dated(part(number))
      : fixed[parts.indexOf(number)] === " um " ? wallTime(part(number))
      : part(number));
  }
}
// A clock value already expressed in the person's zone must not undergo a second conversion.
export function wallTime(time: string) {
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) return time;
  return new Date("1970-01-01T" + time + "Z").toLocaleTimeString(locale(), { timeStyle: "short", timeZone: "UTC" });
}
/** A date the program wrote as TT.MM.JJJJ, optionally followed by „um HH:MM“ or „, HH:MM“ (the time a request lapses), as the
 *  browser region writes dates; anything else as it is. */
export function dated(text: string) {
  const [, day, month, year, time] = /^(\d{2})\.(\d{2})\.(\d{4})(?:(?: um |, )(\d{2}:\d{2}))?$/.exec(text) ?? [];
  const at = new Date(Date.UTC(+year, +month - 1, +day));
  if (!year || at.getUTCDate() !== +day) return text;
  const date = at.toLocaleDateString(locale(), { dateStyle: "medium", timeZone: "UTC" });
  if (!time) return date;
  return date + (language === "de" ? " um " : " at ") + wallTime(time);
}
// Pages the server writes itself (the return from a sign-in elsewhere) read the choice from this cookie.
function remember(value: Language) {
  document.cookie = `lumen-language=${value}; path=/; max-age=31536000; samesite=lax`;
}
// Only a turn of the switch is waiting for confirmation. A preference read from the account
// never becomes a local default for the next person using this browser.
const pendingKey = (user: string) => "lumen-language-pending:" + user;
let owner = "";
let pending: Language | undefined;
export function languageUser(user: string) {
  if (user === owner) return;
  const guest = !owner && pending;
  owner = user;
  pending = undefined;
  try {
    const before = user && (guest || sessionStorage.getItem(pendingKey("")));
    const saved = before || sessionStorage.getItem(pendingKey(user));
    if (saved === "de" || saved === "en") pending = saved;
    if (before && pending) {
      sessionStorage.setItem(pendingKey(user), pending);
      sessionStorage.removeItem(pendingKey(""));
    }
  } catch { if (guest) pending = guest; }
  const shown = pending || (deviceOwner && user && deviceOwner !== user ? browserLanguage : deviceLanguage);
  if (chosen !== shown) void choose(shown, false);
}
export const pendingLanguage = () => pending;
function keepLanguage(value: Language) {
  deviceLanguage = value;
  deviceOwner = owner;
  try {
    localStorage.setItem("lumen-language", value);
    localStorage.setItem("lumen-language-owner", owner);
  } catch {}
}
export function confirmedLanguage(value: Language) {
  if (pending && pending !== value) return;
  keepLanguage(value);
  pending = undefined;
  try { sessionStorage.removeItem(pendingKey(owner)); } catch {}
}
export async function choose(value: Language, publish = true) {
  chosen = value;
  if (publish) {
    pending = value;
    try { sessionStorage.setItem(pendingKey(owner), value); } catch {}
    if (!owner) keepLanguage(value);
  }
  try { remember(value); } catch {}
  for (const notify of listeners) notify();
  if (publish) window.dispatchEvent(new CustomEvent("lumen-language-change", { detail: value }));
  if (value === "en") await loadEnglish();
  if (chosen !== value) return; // chosen anew while loading
  if (value === "de" || english) document.documentElement.lang = language = value;
  for (const notify of listeners) notify();
}
export function LanguageSwitch() {
  const value = useSyncExternalStore(subscribe, preferredLanguage);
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
try { remember(language); } catch {}
