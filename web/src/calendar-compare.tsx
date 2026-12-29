import { X } from "lucide-react";
import { useEffect, useState, useRef } from "react";
import { api } from "./api";
import { tr } from "./i18n";
import { calendarDateTime, calendarTime, shiftCalendarDay } from "./calendar-month";
import type { Appointment } from "./calendar";

export type ChangePreview = Pick<Appointment, "title" | "start" | "end" | "description" | "location">;
export type CalendarComparison = { calendar_id: string; event_id: string; before: ChangePreview; after: ChangePreview };

export function CalendarCompare({
  change,
  choose,
  close,
  later,
  proton,
  allowEdit,
}: {
  later: () => void;
  proton: boolean;
  change: CalendarComparison;
  choose: (value: Appointment) => void;
  close: () => void;
  allowEdit: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [pick, setPick] = useState<"current" | "mine">();
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  const { calendar_id, event_id, before, after } = change;
  const [current, setCurrent] = useState<Appointment>(),
    [error, setError] = useState(""),
    [retry, setRetry] = useState(0);
  useEffect(() => {
    const c = new AbortController();
    setCurrent(undefined);
    setError("");
    const day = before.start.slice(0, 10);
    const range = new URLSearchParams({
      start: shiftCalendarDay(day, -1),
      end: shiftCalendarDay(day, 2),
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      fresh: "true",
    });
    async function read() {
      const page = await api<{ items: Appointment[]; cached?: boolean }>(
        "/calendar/view/" + calendar_id + "/events?" + range,
        undefined,
        undefined,
        c.signal,
      );
      const fresh = page.items.find((a) => a.calendar_id === calendar_id && a.id === event_id);
      if (!fresh?.external || page.cached)
        throw Error(tr("Der aktuelle Termin ist nicht sicher zuzuordnen. Bitte im verbundenen Kalender prüfen."));
      if (!c.signal.aborted) setCurrent(fresh);
    }
    void read().catch((e) => {
      if (!c.signal.aborted) setError(e.message);
    });
    return () => c.abort();
  }, [calendar_id, event_id, before.start, retry]);
  const timeOnly =
    !!current &&
    [after, current].every(
      (e) =>
        e.title === before.title &&
        e.location === before.location &&
        e.description === before.description &&
        e.start.length > 10 &&
        new Date(e.start).toDateString() === new Date(before.start).toDateString() &&
        new Date(e.end).toDateString() === new Date(e.start).toDateString(),
    ) &&
    +new Date(after.end) - +new Date(after.start) === +new Date(current.end) - +new Date(current.start) &&
    after.start !== current.start;
  function card(event: ChangePreview, title: string, selection: "current" | "mine") {
    return (
      <button
        type="button"
        aria-pressed={pick === selection}
        disabled={selection === "mine" && (!allowEdit || current?.external?.readonly)}
        onClick={() => setPick(selection)}
      >
        <span>{title}</span>
        {timeOnly ? (
          <strong>{calendarTime(event.start)}</strong>
        ) : (
          <>
            <strong>{event.title}</strong>
            <span>
              {calendarDateTime(event.start)} –{" "}
              {calendarDateTime(event.end.length === 10 ? shiftCalendarDay(event.end, -1) : event.end)}
            </span>
            {event.location && <span>{event.location}</span>}
            {event.description && <span>{event.description}</span>}
          </>
        )}
      </button>
    );
  }
  return (
    <dialog
      ref={ref}
      className="li-offline-dialog li-compare"
      aria-labelledby="compare-title"
      onCancel={(e) => {
        e.preventDefault();
        later();
      }}
    >
      <header>
        <h2 id="compare-title">{timeOnly ? tr("Welche Zeit stimmt?") : tr("Zwei Stände vergleichen")}</h2>
        <button onClick={later} aria-label={tr("Schließen")}>
          <X size={18} />
        </button>
      </header>
      <p>
        {before.title} · {tr("Dein Stand und der im Kalender unterscheiden sich.")}
      </p>
      <p className="muted">
        {tr("Letzter gemeinsamer Stand")} · {calendarDateTime(before.start)}
      </p>
      {current ? (
        <div className="li-options" data-times={timeOnly}>
          {card(after, tr("In Lumen"), "mine")}
          {card(current, proton ? tr("In Proton") : tr("Verbundener Kalender"), "current")}
        </div>
      ) : error ? (
        <div>
          <p className="error" role="alert">
            {error}
          </p>
          <button onClick={() => setRetry((x) => x + 1)}>{tr("Erneut versuchen")}</button>
        </div>
      ) : (
        <p role="status">{tr("Abgleich läuft …")}</p>
      )}
      <p className="li-notice">
        {tr("Du prüfst deinen Entwurf vor dem Speichern erneut. Der bestehende Termin bleibt bis dahin unverändert.")}
      </p>
      <footer>
        <button onClick={later}>{tr("Später")}</button>
        <button
          className="primary"
          disabled={!current || !pick}
          onClick={() => (pick === "current" ? close() : current && choose(current))}
        >
          {pick === "current"
            ? tr("Aktuellen Termin behalten")
            : timeOnly
              ? tr("Zeit übernehmen")
              : tr("Mit meinem Entwurf weiterarbeiten")}
        </button>
      </footer>
    </dialog>
  );
}
