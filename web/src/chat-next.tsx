// The next appointment on top of the chat list, from her calendar, for who may read it here. A tap asks Lumen with a
// sentence that names only the time: the title may be somebody else's words, and Lumen reads it in her calendar.
import { useEffect, useState } from "react";
import { CalendarDays } from "lucide-react";
import { api } from "./api";
import { liveRefresh } from "./live-refresh";
import type { CalendarInfo } from "./calendar-sharing";
import { locale, tr } from "./i18n";

export type Appointment = { id: string; title: string; start: string };
const say = (text: string, ...values: string[]) => tr(text).replace(/\{(\d)\}/g, (_, at) => values[Number(at)] ?? "");
const DAY = 86_400_000;
/** A calendar date of this device, `days` from today. */
const date = (days: number) => { const at = new Date(); at.setDate(at.getDate() + days); return at.toLocaleDateString("sv-SE"); };
const clock = (start: string) => new Date(start).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
const day = (start: string) => new Date(start).toDateString() === new Date().toDateString() ? tr("Heute") : tr("Morgen");
const spoken = (start: string) => new Date(start).toLocaleDateString(locale(), { weekday: "long", day: "numeric", month: "long" });

/** What the card asks; with `again` also the sentence that has Lumen wake itself for it. */
export const nextSentences = (next: Appointment) => ({
  know: say("Was muss ich vor meinem Termin am {0} um {1} wissen? Nenn zu jeder Zeile die Quelle mit Link.", spoken(next.start), clock(next.start)),
  // Only when 9:30 of that day is still ahead and before the appointment.
  again: new Date(next.start).setHours(9, 30, 0, 0) > Date.now() && new Date(next.start).setHours(9, 30, 0, 0) < Date.parse(next.start)
    ? say("Zeig mir am {0} um 9:30 nochmal, was ich vor meinem Termin um {1} wissen muss.", spoken(next.start), clock(next.start)) : undefined,
});

export function NextAppointment({ ask }: { ask: (next: Appointment) => void }) {
  const [next, setNext] = useState<Appointment>();
  useEffect(() => {
    let live = true;
    const load = () => void (async () => {
      const calendars = (await api<CalendarInfo[]>("/calendar/overview")).filter(row => row.role !== "invited" && !row.archived).slice(0, 50);
      if (!calendars.length) return;
      const found = await api<{ items: Appointment[] }>("/calendar/search", { calendars: calendars.map(row => row.id),
        start: date(0), end: date(2), timezone: Intl.DateTimeFormat().resolvedOptions().timeZone });
      // Timed appointments of the next day; they come in the order they start.
      const soon = found.items.find(item => item.start.length > 10 && Date.parse(item.start) > Date.now() && Date.parse(item.start) < Date.now() + DAY);
      if (live) setNext(soon);
    })().catch(() => undefined);
    load();
    // Again once the connection is back: it may have failed without one.
    const stop = liveRefresh(load, 60000, () => false);
    return () => { live = false; stop(); };
  }, []);
  if (!next || Date.parse(next.start) <= Date.now()) return null;
  return <section className="ch-next" aria-label={tr("Nächster Termin")}>
    <button type="button" onClick={() => ask(next)}>
      <CalendarDays size={18} aria-hidden="true" />
      <span><b>{day(next.start)} {clock(next.start)} · {next.title}</b><small>{tr("Tippen: Was muss ich wissen?")}</small></span>
    </button>
  </section>;
}
