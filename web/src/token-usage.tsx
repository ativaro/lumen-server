import { useEffect, useState } from "react";
import { api, type TokenCounts } from "./api";
import { locale, tr } from "./i18n";

type Row = TokenCounts & { month: string; provider: string; model: string; sessions: number; measured: number };

const labels: Record<keyof TokenCounts, string> = { input: "Eingabe", output: "Ausgabe", reasoning: "Überlegungen", cache_read: "Cache gelesen", cache_write: "Cache geschrieben" };
const keys = Object.keys(labels) as (keyof TokenCounts)[];

export function addCounts(rows: TokenCounts[]): TokenCounts {
  const sum = { input: 0, output: 0, reasoning: 0, cache_read: 0, cache_write: 0 };
  for (const row of rows) for (const key of keys) sum[key] += row[key];
  return sum;
}
function total(counts: TokenCounts) {
  return keys.reduce((n, key) => n + counts[key], 0);
}
/** A token count, short ("1.2 Mio.") or exact. */
export function tokens(value: number, exact = true) {
  return exact ? value.toLocaleString(locale()) : new Intl.NumberFormat(locale(), { notation: "compact", maximumFractionDigits: 1 }).format(value);
}
export function TokenFacts({ counts, exact = true }: { counts: TokenCounts; exact?: boolean }) {
  return <dl className="task-facts">{keys.map(key =>
    <div key={key}><dt>{tr(labels[key])}</dt><dd title={tokens(counts[key])}>{tokens(counts[key], exact)}</dd></div>
  )}</dl>;
}
export function measuredSessions(measured: number, sessions: number) {
  return tr("Gemessen bei {0} von {1} Läufen").replace("{0}", () => String(measured)).replace("{1}", () => String(sessions));
}

function monthName(month: string) {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number - 1, 1)).toLocaleDateString(locale(), { month: "long", year: "numeric", timeZone: "UTC" });
}
function Models({ rows, exact }: { rows: Row[]; exact: boolean }) {
  return <>{rows.map(row => <div className="token-usage-model" key={row.provider + "/" + row.model}>
    <h4>{row.model || tr("Unbekanntes Modell")} {row.provider && <span className="muted">· {row.provider}</span>}</h4>
    <TokenFacts counts={row} exact={exact} />
    <p className="muted">{measuredSessions(row.measured, row.sessions)}</p>
  </div>)}</>;
}

/** The signed-in person's token usage through the engine: this month, then up to twelve before it. */
export function TokenUsage() {
  const [data, setData] = useState<{ current: string; rows: Row[] } | null>(null),
    [error, setError] = useState(""),
    [exact, setExact] = useState(false);
  useEffect(() => {
    const c = new AbortController();
    api<{ current: string; rows: Row[] }>("/token-usage", undefined, undefined, c.signal)
      .then(v => { if (!c.signal.aborted) setData(v); })
      .catch(e => { if (!c.signal.aborted) setError(e.message); });
    return () => c.abort();
  }, []);
  useEffect(() => {
    if (data && location.hash === "#tokenverbrauch") document.getElementById("tokenverbrauch")?.scrollIntoView();
  }, [data]);
  const months = data ? [...new Set(data.rows.map(row => row.month))].filter(month => month !== data.current) : [];
  const current = data?.rows.filter(row => row.month === data.current) ?? [];
  return <section className="panel form-panel token-usage" id="tokenverbrauch">
    <div className="token-usage-heading">
      <h2>{tr("Tokenverbrauch")}</h2>
      {data && data.rows.length > 0 && <button type="button" className="secondary" aria-pressed={exact} onClick={() => setExact(!exact)}>{tr("Genaue Zahlen")}</button>}
    </div>
    <p className="muted">{tr("Token, die Lumen über die Engine für dein Konto verbraucht hat, je Modellanbieter, Modell und Monat (UTC). Das ist kein Kontostand und kein Preis: Wie viel dein Kontingent noch erlaubt, weiß nur dein Modellanbieter.")}</p>
    {error && <p className="error" role="alert">{error}</p>}
    {!data ? !error && <p role="status">{tr("Tokenverbrauch wird geladen …")}</p>
      : data.rows.length === 0 ? <p>{tr("Noch kein Tokenverbrauch erfasst. Sobald Lumen für dich ein Modell nutzt, erscheint er hier.")}</p>
      : <>
        <h3>{monthName(data.current)}</h3>
        {current.length ? <Models rows={current} exact={exact} /> : <p className="muted">{tr("In diesem Monat noch kein Tokenverbrauch.")}</p>}
        {months.length > 0 && <>
          <h3>{tr("Vormonate")}</h3>
          {months.map(month => {
            const rows = data.rows.filter(row => row.month === month);
            const sum = total(addCounts(rows));
            return <details key={month} className="token-usage-month">
              <summary>{monthName(month)} · <span title={tokens(sum)}>{tokens(sum, exact)}</span> {tr("Token insgesamt")}</summary>
              <Models rows={rows} exact={exact} />
            </details>;
          })}
        </>}
      </>}
  </section>;
}
