import { useEffect, useState } from "react";
import { api } from "./api";
import { locale, tr } from "./i18n";

type Budget = { limit: number; used: number; remaining: number; max_limit: number; revision: number };

const MILLION = 1_000_000;
/** Tokens in the unit the budget is shown and set in: millions. */
export const million = (tokens: number) => (tokens / MILLION).toLocaleString(locale(), { maximumFractionDigits: 2 });
/** What the automatic runs of the last 24 hours used of the budget, in the unit it counts in. */
export const usedText = (budget: { used: number; limit: number }) =>
  tr("Verbraucht: {0} von {1} Millionen Token in den letzten 24 Stunden.").replace("{0}", million(budget.used)).replace("{1}", million(budget.limit));

/** The account's budget for automatically started model runs, on the Routinen page: the tokens they may use in 24 hours. */
export function AutomationBudget() {
  const [budget, setBudget] = useState<Budget | null>(null), [limit, setLimit] = useState(""), [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(""), [error, setError] = useState("");
  const load = () => api<Budget>("/automation-budget").then(value => { setBudget(value); setLimit(String(value.limit / MILLION)); }, () => setBudget(null));
  useEffect(() => { void load(); }, []);
  if (!budget) return null;
  async function save(event: React.FormEvent) {
    event.preventDefault(); setBusy(true); setError(""); setStatus("");
    try {
      await api("/automation-budget", { limit: Math.round(Number(limit) * MILLION), revision: budget!.revision }, "PUT");
      setStatus(tr("KI-Budget gespeichert."));
    } catch (e) { setError((e as Error).message); }
    finally { await load(); setBusy(false); }
  }
  return <details className="automation-budget"><summary>{tr("KI-Budget")}</summary>
    <form onSubmit={save}>
      <label>{tr("Millionen Token der automatischen Modellaufträge in 24 Stunden")}<input type="number" min={1} max={budget.max_limit / MILLION} step="any" required
        value={limit} onChange={e => { setLimit(e.target.value); setStatus(""); }} /></label>
      <p className="muted">{usedText(budget)} {tr("Einfache Erinnerungen verbrauchen kein KI-Budget.")}</p>
      <button className="secondary" disabled={busy || Math.round(Number(limit) * MILLION) === budget.limit}>{tr("Speichern")}</button>
      <span role="status">{status}</span>{error && <p className="error" role="alert">{tr(error)}</p>}
    </form>
  </details>;
}
