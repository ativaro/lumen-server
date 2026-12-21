import { useEffect, useState } from "react";
import { ArrowLeft, AtSign, CalendarDays, Plus, RefreshCw, Settings2 } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { InboxConnect } from "./inbox-connect";
import { InboxOAuth, OAuthConfirmation, type Flow } from "./inbox-oauth";
import type { InboxScope } from "./inbox-chat";

export type AccountOptions = { sender_name?: string; signature?: string; archive_folder?: string | null; trash_folder?: string | null; sent_folder?: string | null; drafts_folder?: string | null; spam_folder?: string | null };
export type InboxAccount = { id: string; title: string; address: string; imap_target: string; smtp_target: string; preferences: AccountOptions; revision: number; checked_at?: string; connection_error?: boolean; auth_provider?: "" | "google" | "microsoft" };
type Target = { id: string; host: string; protocol: string; port: number; tls: string };
type CalendarAccount = { id: string; title: string; target_id: string; path: string; revision:number; checked_at:string|null; connection_error:string;provider?:""|"google"|"microsoft";address?:string };
type Form = { id: string; title: string; address: string; username: string; password: string; imap_target: string; smtp_target: string; target_id: string; path: string; preferences: AccountOptions; revision: number; auth_provider?: string };
const empty = (): Form => ({ id: crypto.randomUUID(), title: "", address: "", username: "", password: "", imap_target: "", smtp_target: "", target_id: "", path: "/", preferences: {}, revision: 0 });
export function InboxAccounts({ accounts, refresh, admin, canCreate, onDirty, onContext }: { accounts: InboxAccount[]; refresh: () => Promise<void>; admin: boolean; canCreate: boolean; onDirty: (dirty: boolean) => void; onContext:(scope:InboxScope)=>void }) {
  const [targets, setTargets] = useState<Target[]>([]), [calendars, setCalendars] = useState<CalendarAccount[]>([]);
  const [pane, setPane] = useState<"choose" | "mail" | "caldav" | "calendar_oauth" | "targets" | null>(null), [form, setForm] = useState<Form>(empty);
  const [calendarLogin,setCalendarLogin]=useState<CalendarAccount|null>(null);
  const [folders, setFolders] = useState<{ id: string; name: string }[]>([]);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [removing, setRemoving] = useState<{ kind: "mail" | "calendar"; id: string; title: string } | null>(null);
  const [targetProtocol, setTargetProtocol] = useState("imap");
  useEffect(()=>onContext(pane==="mail"&&form.revision?{area:"accounts",resource:form.id,title:form.title}:{area:"accounts"}),[pane,form.id,form.revision,onContext]);
  useEffect(() => { onDirty(pane === "mail" || pane === "caldav"); return () => onDirty(false); }, [pane, onDirty]);
  const [ready,setReady]=useState<Flow[]>([]),[readyError,setReadyError]=useState(""),[reviewed,setReviewed]=useState(false);
  const returned=new URLSearchParams(location.search).get("oauth")==="review";
  useEffect(()=>{
    if(pane!==null)return;
    let stopped=false,request:AbortController|undefined;
    async function check(){
      if(document.hidden)return;
      request?.abort();const current=new AbortController();request=current;
      try{
        const flows=await api<Flow[]>("/inbox/oauth/ready",undefined,undefined,current.signal);
        if(!current.signal.aborted&&!stopped){setReady(flows);setReviewed(true);setReadyError("");}
      }catch(e){if(!current.signal.aborted&&!stopped){setReady([]);setReadyError((e as Error).message);}}
    }
    void check();window.addEventListener("focus",check);document.addEventListener("visibilitychange",check);
    return()=>{stopped=true;request?.abort();window.removeEventListener("focus",check);document.removeEventListener("visibilitychange",check);};
  },[pane]);
  async function connected(notice?:string) {
    close();setNotice(notice||tr("Konto verbunden."));
    if(returned){const url=new URL(location.href);url.searchParams.delete("oauth");history.replaceState(history.state,"",url);}
    try{await refresh();await load();}catch(e){setError((e as Error).message);}
  }
  async function load() { const [t, c] = await Promise.all([api<Target[]>("/inbox/targets"), api<CalendarAccount[]>("/calendar/accounts")]); setTargets(t); setCalendars(c); }
  async function run(fn: () => Promise<void>) { if (busy) return; setBusy(true); setError(""); setNotice(""); try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); } }
  useEffect(() => { void run(load); }, []);
  async function edit(a: InboxAccount) { const details = await api<InboxAccount & { username: string }>("/inbox/accounts/" + a.id + "/settings"); setForm({ ...empty(), ...details, username: details.username }); setFolders([]); setPane("mail"); }
  async function editCalendar(c: CalendarAccount) { if(c.provider){setCalendarLogin(c);setPane("calendar_oauth");return;} const details=await api<CalendarAccount & {username:string}>("/calendar/accounts/"+c.id+"/settings");setForm({...empty(),...details});setPane("caldav"); }
  function begin(kind: "caldav") { setForm(empty()); setFolders([]); setPane(kind); setError(""); }
  function close() { setPane(null); setForm(empty()); setRemoving(null); }
  const back = <button disabled={busy} onClick={close}><ArrowLeft size={16} />{tr("Zur Kontenübersicht")}</button>;
  return <section>{error && <p className="error" role="alert">{error}</p>}{notice && <p className="li-notice" role="status">{notice}</p>}
    {pane==="calendar_oauth"?<section className="li-editor">{back}<h2>{tr("Kalender verbinden")}</h2><InboxOAuth calendar account={calendarLogin?{...calendarLogin,auth_provider:calendarLogin.provider}:undefined} admin={admin} onConnected={async()=>{setCalendarLogin(null);await connected();}}/><button onClick={()=>begin("caldav")}>{tr("Anderen Kalender über CalDAV verbinden")}</button></section>:pane === "choose" ? <section className="li-editor li-connect-panel">{back}<h2>{tr("E-Mail verbinden")}</h2><InboxConnect admin={admin} canCreate={canCreate} targets={targets} onConnected={connected} onDirty={onDirty}/><details className="li-connect-details"><summary>{tr("Kalender verbinden")}</summary><InboxOAuth calendar admin={admin} onConnected={connected}/><button className="secondary" onClick={()=>begin("caldav")}><CalendarDays size={18}/>{tr("Kalender · CalDAV")}</button></details></section>
    : pane === "mail" || pane === "caldav" ? <section className="li-editor">{back}<h2>{tr(pane === "caldav" ? form.revision?"Kalenderkonto verwalten":"Kalenderkonto verbinden" : form.revision ? "Mailkonto verwalten" : "Mailkonto verbinden")}</h2>
      <form onSubmit={e => { e.preventDefault(); void run(async () => {
        if (pane === "caldav" && form.revision) await api("/calendar/accounts/"+form.id+"/settings",{revision:form.revision,title:form.title,target_id:form.target_id,path:form.path,username:form.username,...(form.password?{password:form.password}:{})},"PATCH");
        else if (pane === "caldav") await api("/calendar/accounts", { id: form.id, title: form.title, target_id: form.target_id, path: form.path, username: form.username, password: form.password, store_credentials: true });
        else if (form.revision) await api("/inbox/accounts/" + form.id + "/settings", { revision: form.revision, title: form.title, preferences: form.preferences, ...(!form.auth_provider ? {username: form.username, imap_target: form.imap_target, smtp_target: form.smtp_target, ...(form.password ? { password: form.password } : {})} : {}) }, "PATCH");
        await refresh(); await load(); close(); setNotice(tr("Konto gespeichert."));
      }); }}><fieldset disabled={busy || !canCreate}>
        <label>{tr("Kontoname")}<input required maxLength={100} value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} /></label>
        {pane === "mail" && <label>{tr("E-Mail-Adresse")}<input type="email" required readOnly={!!form.revision} maxLength={254} value={form.address} onChange={e => setForm({ ...form, address: e.target.value })} /></label>}
        <details className="li-connect-details" open={pane==="caldav" ? true : undefined}><summary>{tr("Verbindungseinstellungen")}</summary>
        {!form.auth_provider && (pane === "mail" ? ["imap", "smtp"] : ["caldav"]).map(protocol => <label key={protocol}>{protocol.toUpperCase()}<select required value={pane === "caldav" ? form.target_id : form[protocol === "imap" ? "imap_target" : "smtp_target"]} onChange={e => setForm({ ...form, [pane === "caldav" ? "target_id" : protocol + "_target"]: e.target.value })}><option value="">{tr("Freigegebenen Server wählen")}</option>{targets.filter(t => t.protocol === protocol).map(t => <option key={t.id} value={t.id}>{t.host}:{t.port} · {t.tls.toUpperCase()}</option>)}</select></label>)}
        {pane === "caldav" && <label>{tr("Kalenderpfad")}<input required maxLength={2000} value={form.path} onChange={e => setForm({ ...form, path: e.target.value })} /></label>}
        {!form.auth_provider && <><label>{tr("Benutzername")}<input required maxLength={300} autoComplete="username" value={form.username} onChange={e => setForm({ ...form, username: e.target.value })} /></label>
        <label>{tr(form.revision ? "Neues Passwort / App-Passwort (optional)" : "Passwort / App-Passwort")}<input type="password" required={!form.revision} maxLength={4000} autoComplete="new-password" value={form.password} onChange={e => setForm({ ...form, password: e.target.value })} /></label>
        {form.revision > 0 && <p className="muted">{tr("Leer lassen, um das gespeicherte Passwort beizubehalten. Bei einem anderen Server oder Benutzernamen das Passwort neu eingeben.")}</p>}
        </>}
        {form.auth_provider && <p className="muted">{tr("Die Anmeldung und Mailserver werden vom Anbieter verwaltet.")}</p>}
        </details>
        {pane === "mail" && <details className="li-connect-details"><summary>{tr("Absender, Signatur und Mailordner")}</summary><div className="li-form-section"><label>{tr("Absendername")}<input maxLength={200} value={form.preferences.sender_name || ""} onChange={e => setForm({ ...form, preferences: { ...form.preferences, sender_name: e.target.value } })} /></label><label>{tr("Signatur")}<textarea rows={4} maxLength={10000} value={form.preferences.signature || ""} onChange={e => setForm({ ...form, preferences: { ...form.preferences, signature: e.target.value } })} /></label>
          {form.revision > 0 && <><h3>{tr("Mailordner")}</h3><button type="button" disabled={busy} onClick={() => void run(async () => { const result = await api<{ folders: { id: string; name: string }[] }>("/inbox/accounts/" + form.id + "/folders"); setFolders(result.folders); })}>{tr("Ordner vom Mailserver laden")}</button>
            {(["archive_folder", "trash_folder", "sent_folder", "drafts_folder", "spam_folder"] as const).map((key, i) => <label key={key}>{tr(["Archiv", "Papierkorb", "Gesendet", "Entwürfe", "Spam"][i])}<select value={form.preferences[key] || ""} onChange={e => setForm({ ...form, preferences: { ...form.preferences, [key]: e.target.value || null } })}><option value="">{tr("Nicht zugeordnet")}</option>{!folders.some(f => f.id === form.preferences[key]) && form.preferences[key] && <option value={form.preferences[key]!}>{tr("Gespeicherter Ordner")}</option>}{folders.map(f => <option key={f.id} value={f.id}>{f.name}</option>)}</select></label>)}</>}
        </div></details>}
        {!form.revision && <label className="check"><input type="checkbox" name="store_credentials" required />{tr("Zugang dauerhaft auf diesem Server speichern.")}</label>}
        <p className="muted">{tr("Zugangsdaten werden mit dem separaten Serverschlüssel verschlüsselt gespeichert. Der Serverbetreiber kann sie entschlüsseln.")}</p>
        {!targets.length && <p className="li-notice">{tr("Erlaube zuerst den Mail- oder CalDAV-Server über die Administration in der Kontenübersicht.")}</p>}
        <div className="inline-actions"><button className="primary">{tr("Konto speichern")}</button><button type="button" onClick={close}>{tr("Abbrechen")}</button></div>
      </fieldset></form>{form.auth_provider && <InboxOAuth account={accounts.find(a => a.id === form.id)} onConnected={connected} admin={admin} />}</section>
    : pane === "targets" && admin ? <section className="li-editor">{back}<h2>{tr("Serverfreigaben")}</h2><p className="muted">{tr("Erlaube hier die Server, mit denen Lumen für Mail und Kalender kommunizieren darf. TLS bleibt erforderlich.")}</p>
      <form onSubmit={e => { e.preventDefault(); const element = e.currentTarget; const data = Object.fromEntries(new FormData(element)); void run(async () => { await api("/inbox/targets", { ...data, port: Number(data.port), tls: targetProtocol === "caldav" ? "ssl" : data.tls }); element.reset(); await load(); }); }}><fieldset disabled={busy}>
        <label>{tr("Hostname")}<input name="host" required /></label><label>{tr("Port")}<input name="port" type="number" min={1} max={65535} required defaultValue={993} /></label><label>{tr("Protokoll")}<select name="protocol" value={targetProtocol} onChange={e => setTargetProtocol(e.target.value)}><option value="imap">IMAP</option><option value="smtp">SMTP</option><option value="caldav">CalDAV · HTTPS</option></select></label><label>TLS<select name="tls" disabled={targetProtocol === "caldav"}><option value="ssl">TLS</option><option value="starttls">STARTTLS</option></select></label><button className="primary">{tr("Server erlauben")}</button></fieldset></form>
      {targets.map(t => <div className="li-row" key={t.id}><div><strong>{t.host}:{t.port}</strong><p>{t.protocol.toUpperCase()} · {t.tls.toUpperCase()}</p></div><button disabled={busy} onClick={() => { if (confirm(tr("Diesen Mailserver für alle Konten sperren?"))) void run(async () => { await api("/inbox/targets/" + t.id, undefined, "DELETE"); await load(); }); }}>{tr("Mailserver sperren")}</button></div>)}
    </section> : <>
      {readyError&&<p role="alert" className="error">{readyError}</p>}
      {ready.map(flow=><section className="li-form-section li-notice" key={flow.id}>
        <h3>{tr("Anmeldung bestätigen")}</h3>
        <OAuthConfirmation flow={flow} onCancel={()=>setReady(rows=>rows.filter(r=>r.id!==flow.id))} accountTitle={flow.calendar_id?calendars.find(c=>c.id===flow.calendar_id)?.title:accounts.find(a=>a.id===flow.account_id)?.title}
          onConnected={async()=>{setReady(rows=>rows.filter(r=>r.id!==flow.id));await connected();}}/>
      </section>)}
      {returned&&reviewed&&!ready.length&&!notice&&!readyError&&<p className="li-notice" role="status">{tr("In dieser Sitzung ist keine Anmeldung zur Bestätigung offen. Falls du die Anmeldung in der Lumen-App gestartet hast, öffne dort Inbox → Konten.")}</p>}

      <div className="li-pagehead"><div><h2>{tr("Konten")}</h2><p>{tr("Post und Kalender. Jedes Konto behält seine eigene Identität.")}</p></div><button className="primary" disabled={busy || !canCreate} onClick={() => setPane("choose")}><Plus size={16} />{tr("Konto hinzufügen")}</button></div>
      {accounts.map(a => <div className="li-row" key={a.id}><span className="li-avatar"><AtSign size={18} /></span><div><strong>{a.title}</strong><p>{a.address}</p><small>{tr(a.connection_error ? "Verbindung prüfen" : a.checked_at ? "Verbindung geprüft" : "Noch nicht geprüft")} · {a.auth_provider === "google" ? "Google" : a.auth_provider === "microsoft" ? "Microsoft" : "IMAP / SMTP"}</small></div><div className="li-row-actions"><button disabled={busy} onClick={() => void run(() => edit(a))}>{tr("Verwalten")}</button><button disabled={busy} onClick={() => void run(async () => { const result = await api<{ imap: boolean; smtp: boolean }>("/inbox/accounts/" + a.id + "/check", {}); await refresh(); setNotice(tr(result.imap && result.smtp ? "IMAP und SMTP sind erreichbar. Es wurde keine Mail gesendet." : a.auth_provider ? "Die Mailverbindung ist unvollständig. Prüfe die Anmeldung unter Verwalten und erlaube beim Anbieter den Postfachzugriff." : "Die Verbindung ist unvollständig. Prüfe Server, Benutzername und App-Passwort.")); })}><RefreshCw size={16} />{tr("Verbindung prüfen")}</button><button disabled={busy} onClick={() => setRemoving({ kind: "mail", id: a.id, title: a.title })}>{tr("Entfernen")}</button></div></div>)}
      {calendars.map(c => <div className="li-row" key={c.id}><span className="li-avatar"><CalendarDays size={18} /></span><div><strong>{c.title}</strong><p>{c.provider?c.provider+" · "+c.address:"CalDAV · "+targets.find(t => t.id === c.target_id)?.host}</p><small>{tr(c.connection_error?"Verbindung prüfen":c.checked_at?"Verbindung geprüft":"Noch nicht geprüft")}</small></div><div className="li-row-actions"><button disabled={busy} onClick={()=>void run(async()=>{await api("/calendar/accounts/"+c.id+"/sync",{});await load();setNotice(tr("Kalender abgeglichen."));})}>{tr("Abgleichen")}</button><button disabled={busy} onClick={()=>void run(()=>editCalendar(c))}>{tr("Verwalten")}</button><button disabled={busy} onClick={()=>void run(async()=>{const result=await api<{connected:boolean}>("/calendar/accounts/"+c.id+"/check",{});await load();setNotice(tr(result.connected?"Kalenderverbindung geprüft. Kein Termin wurde verändert.":"Kalenderzugang prüfen."));})}>{tr("Verbindung prüfen")}</button><button disabled={busy} onClick={() => setRemoving({ kind: "calendar", id: c.id, title: c.title })}>{tr("Entfernen")}</button></div></div>)}
      {!accounts.length && !calendars.length && <p className="li-empty">{tr("Noch kein Konto verbunden. Aufgaben, Kontakte und Lumen-Kalender funktionieren auch ohne Mailanbieter.")}</p>}
      {removing && <div className="li-notice"><h3>{removing.title} · {tr("Verbindung entfernen?")}</h3><p>{tr("Der gespeicherte Zugang wird gelöscht. Offene und geplante Nachrichten werden nicht versendet. Nachrichten und Termine beim Anbieter sowie gespeicherte Kopien in Inbox bleiben erhalten.")}</p><div className="inline-actions"><button disabled={busy} onClick={() => setRemoving(null)}>{tr("Behalten")}</button><button disabled={busy} onClick={() => void run(async () => { await api((removing.kind === "mail" ? "/inbox/accounts/" : "/calendar/accounts/") + removing.id, undefined, "DELETE"); setRemoving(null); await refresh(); await load(); })}>{tr("Verbindung entfernen")}</button></div></div>}
      {admin && <div className="li-form-section"><button onClick={() => setPane("targets")}><Settings2 size={16} />{tr("Serverfreigaben verwalten")}</button></div>}
    </>}
  </section>;
}
