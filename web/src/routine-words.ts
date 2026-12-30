import { locale, tr, wallTime } from "./i18n";

export function routineTime(time: string, timeZone?: string) {
  const date = new Date(time);
  if (Number.isNaN(date.valueOf())) return time;
  try { return date.toLocaleString(locale(), {timeZone, dateStyle:"medium", timeStyle:"short"}); }
  catch { return time; }
}

export function plannedLabel(time: string | null, future: string, past = "Geplant für") {
  return tr(time && Date.parse(time) <= Date.now() ? past : future);
}

export function plannedTime(time: string, future: string, timeZone?: string) {
  return plannedLabel(time, future) + " " + routineTime(time, timeZone);
}

export function routineZone(zone: string) {
  return zone && zone !== Intl.DateTimeFormat().resolvedOptions().timeZone ? " · " + zone : "";
}

/** The start of the Herzschlag template: every hour from 8 to 21. */
export const daytime = "0 8-21 * * *";
export const daytimeLabel = () => tr("Stündlich · {0} bis {1}")
  .replace("{0}", wallTime("08:00")).replace("{1}", wallTime("21:00"));

const WEEKDAYS = ["Sonntags", "Montags", "Dienstags", "Mittwochs", "Donnerstags", "Freitags", "Samstags"];
const SHORT = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];

/** The weekdays a cron field names (numbers, names, lists, ranges), Monday first; null where it says anything else. */
function weekdays(field: string) {
  const days = new Set<number>();
  for (const part of field.toUpperCase().split(",")) {
    const ends = part.split("-").map(day => /^[0-7]$/.test(day) ? Number(day) : SHORT.indexOf(day));
    const [from, to = from] = ends;
    if (ends.length > 2 || from < 0 || to < from) return null;
    for (let day = from; day <= to; day++) days.add(day % 7);
  }
  return [...days].sort((a, b) => (a + 6) % 7 - (b + 6) % 7);
}

/** A cron plan in words where it names one time of day, on weekdays or on days of the month, else as written. */
export function cronText(cron: string) {
  if (cron === daytime) return daytimeLabel();
  const [minute, hour, day, month, weekday, more] = cron.trim().split(/\s+/);
  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour) || month !== "*" || !weekday || more) return cron;
  const at = ", " + wallTime(hour.padStart(2, "0") + ":" + minute.padStart(2, "0"));
  if (weekday === "*") {
    if (day === "*") return tr("Täglich") + at;
    return /^\d+(,\d+)*$/.test(day) ? tr("Monatlich am Tag {0}").replace("{0}", day.replace(/,/g, ", ")) + at : cron;
  }
  // Day of the month and weekday together mean either of the two: left as written.
  if (day !== "*") return cron;
  if (weekday === "1-5") return tr("Montag bis Freitag") + at;
  const days = weekdays(weekday);
  return days ? days.map(d => tr(WEEKDAYS[d])).join(", ") + at : cron;
}
