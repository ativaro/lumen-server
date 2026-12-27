import { useEffect, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

export type CalendarInfo = { rights_known?:boolean;stamp?:string;source?:"native"|"caldav"|"google"|"microsoft";account_id?:string; id: string; title: string; role: "owner" | "reader" | "editor" | "invited"; revision: number; owner_name: string; grant_id?: string; archived?: boolean; shared?: boolean; invited_role?: "reader" | "editor" };
type Share = { id: string; role: "reader" | "editor"; state: string; revision: number; person: { name: string; email: string } };

export function CalendarSharing({ calendar, close }: { calendar: CalendarInfo; close: () => void }) {
  const [shares, setShares] = useState<Share[]>([]);
  const [email, setEmail] = useState(""), [role, setRole] = useState<"reader" | "editor">("reader");
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const path = "/calendar/local/" + calendar.id + "/shares";
  async function refresh() { setShares(await api(path)); }
  async function run(fn: () => Promise<void>) {
    if (busy) return; setBusy(true); setError(""); setNotice("");
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  useEffect(() => { void run(refresh); }, [calendar.id]);
  return <section className="li-editor">
    <button onClick={close} disabled={busy}><ArrowLeft size={16} />{tr("Zur Kalenderübersicht")}</button>
    <h2>{calendar.title} · {tr("Gemeinsam nutzen")}</h2>
    <p className="muted">{tr("Nur eingeladene Lumen-Nutzer erhalten Zugriff. Ansehen erlaubt das Lesen, Bearbeiten zusätzlich Terminänderungen und Papierkorb. Nur der Eigentümer verwaltet Freigaben. Private Originalmail-Verweise bleiben beim Ersteller.")}</p>
    {error && <p role="alert" className="error">{error}</p>}{notice && <p role="status" className="li-notice">{notice}</p>}
    {shares.map(s => <div className="li-row" key={s.id}><div><strong>{s.person.name}</strong><p>{s.person.email}</p><small>{tr(s.state === "pending" ? "Einladung offen" : "Angenommen")}</small></div>
      <label>{tr("Berechtigung")}<select aria-label={tr("Berechtigung") + " " + s.person.name} disabled={busy} value={s.role} onChange={e => { const next = e.target.value; void run(async () => { await api(path + "/" + s.id, { role: next, revision: s.revision }, "PUT"); await refresh(); }); }}><option value="reader">{tr("Ansehen")}</option><option value="editor">{tr("Bearbeiten")}</option></select></label>
      <button disabled={busy} onClick={() => void run(async () => { await api(path + "/" + s.id + "?revision=" + s.revision, undefined, "DELETE"); await refresh(); setNotice(tr("Freigabe widerrufen.")); })}>{tr("Zugriff entfernen")}</button></div>)}
    <form className="li-form-section" onSubmit={e => { e.preventDefault(); void run(async () => { await api(path, { email, role, revision: calendar.revision }); setEmail(""); await refresh(); setNotice(tr("Einladung in Lumen bereitgestellt.")); }); }}>
      <h3>{tr("Person einladen")}</h3>
      <label>{tr("E-Mail des Lumen-Kontos")}<input type="email" required value={email} onChange={e => setEmail(e.target.value)} /></label>
      <label>{tr("Berechtigung")}<select value={role} onChange={e => setRole(e.target.value as typeof role)}><option value="reader">{tr("Ansehen")}</option><option value="editor">{tr("Bearbeiten")}</option></select></label>
      <button className="primary" disabled={busy}>{tr("Einladen")}</button>
    </form>
  </section>;
}
