// A person's or a group's picture, the short way of saying when, and the words of a voice message, for Chat & Meet
// and the search over all apps.
import { useState } from "react";
import { AppIcon } from "./app-icon";
import { locale, tr } from "./i18n";
import "./chat-face.css";

// A chat draws hundreds of times at once, and making the format costs more than using it. Kept per language and offset
// from UTC, so that another time zone gets its own.
const formats = new Map<string, Intl.DateTimeFormat>();
export function clock(value: string) {
  const at = new Date(value), key = locale() + at.getTimezoneOffset();
  const format = formats.get(key) ?? new Intl.DateTimeFormat(locale(), { hour: "2-digit", minute: "2-digit" });
  formats.set(key, format);
  return format.format(at);
}
// Whole days between a time and today, by the calendar of this device.
export const ago = (value: string) => Math.round((new Date().setHours(0, 0, 0, 0) - new Date(value).setHours(0, 0, 0, 0)) / 86400000);
export function stamp(value: string) {
  const days = ago(value);
  if (days === 0) return clock(value);
  if (days === 1) return tr("Gestern");
  return new Date(value).toLocaleDateString(locale(), days < 7 ? { weekday: "short" } : { day: "2-digit", month: "2-digit", year: "2-digit" });
}
export const mmss = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
/** The words of a voice message, under its player; long ones are folded to a few lines. */
export function SaidText({ text }: { text: string }) {
  const [all, setAll] = useState(false), long = text.length > 240;
  return <div className="ch-said">
    <p className={long && !all ? "folded" : undefined}>{text || tr("Keine Sprache erkannt.")}</p>
    {long && <button type="button" className="ch-quiet" aria-expanded={all} onClick={() => setAll(!all)}>{all ? tr("Weniger zeigen") : tr("Mehr")}</button>}
  </div>;
}
// The same colour for the same person on every device.
export const tint = (id: string) => 1 + [...id].reduce((sum, char) => sum + char.charCodeAt(0), 0) % 4;
const initial = (name: string) => [...name.trim()][0]?.toLocaleUpperCase() ?? "?";

export function Face({ group, icon, person, name, large }: { group: boolean; icon?: string; person?: string; name: string; large?: boolean }) {
  return <span className={"ch-face" + (large ? " large" : "") + (group ? "" : " p" + tint(person ?? ""))} aria-hidden="true">
    {group ? <AppIcon name={"group-" + icon} size={large ? 52 : 30} /> : initial(name)}
  </span>;
}
