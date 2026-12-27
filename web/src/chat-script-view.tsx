// The transcript of a meeting, read beside the chat: what was said, in the order it was said, under the names of those who
// said it. Every member of the chat reads it, running or over, from when they joined the chat; a guest never does.
// A time of the minutes (`chat-script.ts`) opens it at the line it names, a hit of the search or a source of Lumen at
// the line with that number.
import { useCallback, useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { api } from "./api";
import { lineAt, MISSING, offsets, stamp, type Line } from "./chat-script";
import { locale, tr } from "./i18n";
import { Loading } from "./loading";

type Transcript = { title: string; began: string; ended: string | null; script: boolean; lines: Line[] };
const say = (text: string, value: string) => tr(text).replace("{0}", () => value);
// A guest speaks under a name with the word after it that the server wrote.
const who = (from: string) => from.replace(/ \(Gast\)$/, ` (${tr("Gast")})`);
const when = (value: string) => new Date(value).toLocaleString(locale(), { weekday: "short", day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" });

export function ChatScript({ meeting, at, line, close }: { meeting: string; at?: number; line?: number; close: () => void }) {
  const [found, setFound] = useState<Transcript>(), [error, setError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null), list = useRef<HTMLOListElement>(null);
  const read = useCallback(() => {
    setError("");
    api<Transcript>(`/meetings/${meeting}/lines`).then(setFound, e => setError((e as Error).message));
  }, [meeting]);
  useEffect(() => { setFound(undefined); read(); }, [read]);

  const lines = found?.lines ?? [], seconds = offsets(lines);
  const numbered = lines.findIndex(row => row.number === line);
  const target = numbered >= 0 ? { index: numbered, exact: true } : at === undefined || !lines.length ? undefined : lineAt(lines, at);
  const hit = target?.exact ? target.index : -1;
  // What opened it is shown: the line, or the place where it should have stood; the heading when nothing was named.
  const loaded = !!found;
  useEffect(() => {
    if (!loaded) return;
    const row = target && target.index >= 0 ? list.current?.children[target.index] as HTMLElement | undefined : undefined;
    if (row) { row.scrollIntoView({ block: "center" }); if (hit >= 0) row.focus({ preventScroll: true }); else heading.current?.focus({ preventScroll: true }); }
    else heading.current?.focus();
  }, [loaded, at, line]);

  const live = found && !found.ended;
  return <aside className="ch-side cs" id="ch-side" aria-label={tr("Mitschrift")} onKeyDown={event => { if (event.key === "Escape") close(); }}>
    <div className="ch-sidehead">
      <div className="cs-title">
        <h2 ref={heading} tabIndex={-1}>{tr("Mitschrift")}</h2>
        {found && <small>{(found.title || tr("Besprechung")) + " · " + when(found.began)}{live && " · " + tr("Läuft")}</small>}
      </div>
      {live && <button className="secondary" onClick={read}>{tr("Neu laden")}</button>}
      <button className="ch-close" aria-label={tr("Nebenansicht schließen")} onClick={close}><X size={18} aria-hidden="true" /></button>
    </div>
    {at !== undefined && target && target.index >= 0 && !target.exact && <p className="cs-miss" role="status">{say("Bei {0} steht keine Zeile. Gezeigt wird die nächste.", stamp(at))}</p>}
    <div className="ch-sidebody">
      {!found && !error && <Loading />}
      {error && <><p className="error" role="alert">{error}</p><button className="secondary" onClick={read}>{tr("Erneut versuchen")}</button></>}
      {found && !lines.length && <p className="cs-empty">{tr("Hier steht keine Mitschrift. Du liest, was seit deinem Beitritt zu diesem Chat gesagt wurde.")}</p>}
      {!!lines.length && <ol className="cs-lines" ref={list}>
        {lines.map((line, index) => <li key={line.number} tabIndex={-1} aria-current={index === hit ? "true" : undefined}>
          <time dateTime={line.at} title={new Date(line.at).toLocaleTimeString(locale())}>{stamp(seconds[index])}</time>
          <div><b>{who(line.from)}</b><span>{line.words === MISSING ? tr(MISSING) : line.words}</span></div>
        </li>)}
      </ol>}
    </div>
  </aside>;
}
