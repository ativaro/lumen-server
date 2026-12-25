// A thing of another app that its sender lets be read in the chat (`rust/src/chat_links.rs`, `read`): beside the chat,
// on a phone on a sheet. Read only; its few facts and its words, which come in portions and are shown once whole.
import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { X } from "lucide-react";
import { Answer } from "./answer";
import { api } from "./api";
import { shiftCalendarDay } from "./calendar-layout";
import { codeTypes, householdTypes } from "./chat-links";
import { locale, tr } from "./i18n";
import { Loading } from "./loading";

type Facts = { done?: boolean; due?: string; start?: string; end?: string; repeat?: string; location?: string;
  recurrence?: { interval?: number; weekdays?: number[]; count?: number; until?: string };
  attendees?: string[]; sender?: string; to?: string; sent?: string; truncated?: boolean; mode?: string; type?: string;
  url?: string; provider?: string; reference?: string; starts?: string };
type Part = { kind: string; title: string; fields: Facts; text: string; updated: string | null; next: number | null };

/** The whole thing as it is now. One that changes between two portions is read again from the start. */
async function whole(path: string): Promise<Part> {
  for (;;) {
    const first = await api<Part>(path);
    let part = first, text = first.text;
    while (part.next !== null && part.updated === first.updated) {
      part = await api<Part>(`${path}?from=${part.next}`);
      text += part.text;
    }
    if (part.updated === first.updated) return { ...first, text };
  }
}

/** „heute 14:02“, or the day with its time. */
function stand(value: string) {
  const at = new Date(value), time = at.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
  return at.toDateString() === new Date().toDateString() ? `${tr("heute")} ${time}`
    : `${at.toLocaleDateString(locale(), { day: "2-digit", month: "2-digit", year: "numeric" })} ${time}`;
}

/** A day, or a moment, with its year; what a mail says that is no date stays as it says it. */
const dated = (value: string) => value.length === 10
  ? new Date(value + "T12:00").toLocaleDateString(locale(), { day: "2-digit", month: "2-digit", year: "numeric" })
  : Number.isNaN(Date.parse(value)) ? value : stand(value);

const repeats: Record<string, string> = { daily: "Täglich", weekly: "Wöchentlich", monthly: "Monatlich", yearly: "Jährlich" };

/** The facts a thing carries beside its words, named as its app names them. */
function facts(kind: string, f: Facts): [string, ReactNode][] {
  // A whole day ends on the day after its last one.
  const end = f.end && (f.end.length === 10 ? shiftCalendarDay(f.end, -1) : f.end);
  const series = f.recurrence;
  const rows: [string, ReactNode][] = [
    ["Art", kind === "code" ? tr(codeTypes[f.type!] ?? "Code-Projekt") : kind === "household" ? tr(householdTypes[f.type!] ?? "Vertrag")
      : kind === "recording" && tr(f.mode === "radio" ? "Hörstück" : "Aufnahme")],
    ["Status", f.done !== undefined && tr(f.done ? "erledigt" : "noch offen")],
    ["Von", f.sender], ["An", f.to], ["Datum", f.sent && dated(f.sent)],
    ["Beginn", f.start && dated(f.start)], ["Ende", end && end !== f.start && dated(end)],
    ["Wiederholung", f.repeat && tr(repeats[f.repeat] ?? f.repeat)],
    ["Intervall", !!series?.interval && series.interval > 1 && series.interval],
    ["Wochentage", series?.weekdays?.map(day => tr(["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"][day])).join(", ")],
    ["Anzahl", series?.count], ["Bis", series?.until && dated(series.until)],
    ["Ort", f.location], ["Teilnehmende", f.attendees?.join(", ")],
    ["Anbieter / Hersteller", f.provider], ["Vertrags- / Seriennummer", f.reference],
    ["Beginn / Kaufdatum", f.starts && dated(f.starts)],
    [kind === "household" ? "Frist / Termin" : "Fällig", f.due && dated(f.due)],
    ["Adresse", f.url && (/^https?:\/\//i.test(f.url) ? <a href={f.url} target="_blank" rel="noopener noreferrer">{f.url}</a> : f.url)],
  ];
  return rows.filter(row => !!row[1]);
}

/** `version` changes with what the chat shows of the reference: what was ended is asked again and goes. */
export function ChatRead({ path, from, version, close }: { path: string; from: string; version: string; close: () => void }) {
  const [found, setFound] = useState<Part>(), [failed, setFailed] = useState<"gone" | "error">(), [again, setAgain] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    let live = true;
    setFailed(undefined);
    whole(path).then(part => { if (live) setFound(part); }, e => {
      if (!live) return;
      const gone = (e as { status?: number }).status === 404;
      if (gone) setFound(undefined);
      setFailed(gone ? "gone" : "error");
    });
    return () => { live = false; };
  }, [path, version, again]);
  useEffect(() => { heading.current?.focus(); }, []);
  const title = failed === "gone" ? tr("Nicht mehr zu sehen")
    : found ? found.title || tr(found.kind === "mail" ? "Ohne Betreff" : "Ohne Titel") : "";
  const rows = found ? facts(found.kind, found.fields) : [];
  return <aside className="ch-side ch-read" id="ch-side" aria-label={title || tr("Wird geladen …")} onKeyDown={event => { if (event.key === "Escape") close(); }}>
    <div className="ch-sidehead">
      <div className="cs-title"><h2 ref={heading} tabIndex={-1}>{title}</h2></div>
      <button className="ch-close" aria-label={tr("Nebenansicht schließen")} onClick={close}><X size={18} aria-hidden="true" /></button>
    </div>
    <div className="ch-sidebody">
      {found && <small>{[tr("Von {0}").replace("{0}", () => from), found.updated && tr("Stand {0}").replace("{0}", () => stand(found.updated!)), tr("nur lesen")].filter(Boolean).join(" · ")}</small>}
      {!found && !failed && <Loading />}
      {failed === "gone" && <p role="status">{tr("Beendet, oder es gibt das nicht mehr.")}</p>}
      {failed === "error" && <><p className="error" role="alert">{tr("Gerade nicht lesbar.")}</p><button className="secondary" onClick={() => setAgain(n => n + 1)}>{tr("Noch einmal")}</button></>}
      {rows.length > 0 && <dl className="ch-facts">{rows.map(([label, value]) => <Fragment key={label}><dt>{tr(label)}</dt><dd>{value}</dd></Fragment>)}</dl>}
      {found?.fields.truncated && <p className="muted">{tr("Sehr langer Nachrichtentext wurde gekürzt. Das Original bleibt im Postfach erhalten.")}</p>}
      {/* Notes and conversations are written in Markdown; the rest is shown as it was typed or sent. */}
      {found && (!found.text ? !rows.length && <p className="muted">{tr("Mehr steht nicht darin.")}</p>
        : found.kind === "note" || found.kind === "conversation" ? <Answer text={found.text} headings={3} />
        : <p className="ch-plain">{found.text}</p>)}
    </div>
  </aside>;
}
