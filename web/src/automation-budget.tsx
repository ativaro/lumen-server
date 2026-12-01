import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Budget = { daily_limit: number; remaining: number; max_limit: number; revision: number };

/** The account's limit for automatically started model runs, on the Routinen page. */
export function AutomationBudget() {
  const [budget, setBudget] = useState<Budget | null>(null), [limit, setLimit] = useState(""), [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(""), [error, setError] = useState("");
  const load = () => api<Budget>("/automation-budget").then(value => { setBudget(value); setLimit(String(value.daily_limit)); }, () => setBudget(null));
  useEffect(() => { void load(); }, []);
  if (!budget) return null;
  async function save(event: React.FormEvent) {
    event.preventDefault(); setBusy(true); setError(""); setStatus("");
    try {
      await api("/automation-budget", { daily_limit: Number(limit), revision: budget!.revision }, "PUT");
      setStatus(tr("KI-Budget gespeichert."));
    } catch (e) { setError((e as Error).message); }
    finally { await load(); setBusy(false); }
  }
  return <details className="automation-budget"><summary>{tr("KI-Budget")}</summary>
    <form onSubmit={save}>
      <label>{tr("Automatische Modellaufträge in 24 Stunden")}<input type="number" min={1} max={budget.max_limit} required
        value={limit} onChange={e => { setLimit(e.target.value); setStatus(""); }} /></label>
      <p className="muted">{tr("Noch")} {budget.remaining} {tr("von")} {budget.daily_limit} {tr("automatischen KI-Läufen frei.")} {tr("Einfache Erinnerungen verbrauchen kein KI-Budget.")}</p>
      <button className="secondary" disabled={busy || Number(limit) === budget.daily_limit}>{tr("Speichern")}</button>
      <span role="status">{status}</span>{error && <p className="error" role="alert">{tr(error)}</p>}
    </form>
  </details>;
}
