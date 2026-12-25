import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";
import { ServiceConnect } from "./service-setup";

type Connection = { id: string; title: string; enabled: boolean; program?: unknown; credential_source?: string };

/** A Google calendar over one of the person's own service connections; the account keeps nothing of the sign-in. */
export function GoogleCalendar({ onConnected }: { onConnected: () => Promise<void> }) {
  const [rows, setRows] = useState<Connection[]>([]), [chosen, setChosen] = useState(""), [identity] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  useEffect(() => {
    api<Connection[]>("/services/mcp").then(all => setRows(all.filter(c => c.enabled && !c.program && c.credential_source !== "vault"))).catch(e => setError((e as Error).message));
  }, []);
  async function attach(service: { id: string; title: string }) {
    await api("/calendar/accounts/connection", { id: identity, service_id: service.id, title: service.title.slice(0, 100) });
    // What the first look at the calendars finds wrong is shown on the account.
    await api("/calendar/accounts/" + identity + "/sync", {}).catch(() => undefined);
    await onConnected();
  }
  async function connect() {
    const service = rows.find(c => c.id === chosen);
    if (!service || busy) return;
    setBusy(true); setError("");
    try { await attach(service); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  return <div className="li-connect-calendar">
    <ServiceConnect app="calendar" onConnected={attach} />
    {rows.length > 0 && <>
      <label>{tr("Google-Kalender über einen Dienstzugang")}<select value={chosen} onChange={e => setChosen(e.target.value)}><option value="">{tr("Dienstzugang wählen")}</option>{rows.map(c => <option key={c.id} value={c.id}>{c.title}</option>)}</select></label>
      <button disabled={busy || !chosen} onClick={() => void connect()}>{tr("Google-Kalender verbinden")}</button>
    </>}
    {error && <p className="error" role="alert">{error}</p>}
  </div>;
}
