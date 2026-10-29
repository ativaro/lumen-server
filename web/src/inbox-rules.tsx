import { useEffect, useState } from "react";
import { ArrowLeft, ArrowUp, Plus } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import type {InboxMessage} from "./inbox-mail";
import type { InboxScope } from "./inbox-chat";

type Rule = { id: string; revision: number; name: string; account_id: string;source_id?:string|null; field: "sender" | "subject" | "attachment"; value: string; action: "move" | "important" | "snooze"|"label";label?:string|null; destination: string | null; enabled: boolean; position: number; last_error?: string; checked_at?: string | null };
type Account = { id: string; title: string; address: string };
type Folder = { id: string; name: string };

export function InboxRules({ initial,accounts, canCreate, onDirty, onContext }: { initial?:InboxMessage|null;accounts: Account[]; canCreate: boolean; onDirty: (dirty: boolean) => void; onContext:(scope:InboxScope)=>void }) {
  const [rows, setRows] = useState<Rule[]>([]), [editing, setEditing] = useState<Rule | null>(()=>initial?{id:crypto.randomUUID(),revision:0,name:(tr('Post von')+' '+initial.sender).slice(0,200),account_id:initial.account_id,source_id:initial.reference_id,field:'sender',value:(initial.sender.match(/<([^>]+)>/)?.[1]||initial.sender).slice(0,300),action:'important',destination:null,label:null,enabled:false,position:0}:null);
  const [folders, setFolders] = useState<Folder[]>([]), [preview, setPreview] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [confirmDelete, setConfirmDelete] = useState(false);
  useEffect(()=>onContext(editing?.revision?{area:"rules",resource:editing.id,title:editing.name}:{area:"rules"}),[editing?.id,editing?.revision,onContext]);
  useEffect(() => { onDirty(!!editing); return () => onDirty(false); }, [editing, onDirty]);
  function payload(rule: Rule) { const { last_error, checked_at, ...body } = rule; return body; }
  async function load() { setRows(await api("/inbox/rules")); }
  async function run(fn: () => Promise<void>) { if (busy) return; setBusy(true); setError(""); try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); } }
  useEffect(() => { void run(load); }, []);
  useEffect(() => {
    if (!editing?.account_id) { setFolders([]); return; }
    const controller = new AbortController();
    void api<{ folders: Folder[] }>("/inbox/accounts/" + editing.account_id + "/folders", undefined, undefined, controller.signal).then(v => { if (!controller.signal.aborted) setFolders(v.folders); }).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [editing?.account_id]);
  function edit(rule?: Rule) { setPreview(""); setConfirmDelete(false); setEditing(rule ? { ...rule } : { id: crypto.randomUUID(), revision: 0, name: "", account_id: accounts[0]?.id || "", field: "sender", value: "", action: "important", destination: null, enabled: true, position: rows.length }); }
  function sentence(r: Rule) { return tr(r.field === "sender" ? "Absender enthält" : r.field === "subject" ? "Betreff enthält" : "Anhangname enthält") + " „" + r.value + "“ → " + tr(r.action === "move" ? "Verschieben" : r.action === "important" ? "Wichtig markieren" : r.action==='label'?'Label':"Morgen um 09:00 vorlegen")+(r.action==='label'?' „'+r.label+'“':''); }
  return <section>{error && <p className="error" role="alert">{error}</p>}
    {editing ? <section className="li-editor"><button disabled={busy} onClick={() => setEditing(null)}><ArrowLeft size={16} />{tr("Zur Regelübersicht")}</button><h2>{tr(editing.revision ? "Regel bearbeiten" : "Neue Regel")}</h2>
      {editing.source_id&&<a className="button" href={'?app=inbox&mail='+editing.source_id}>{tr('Originalmail öffnen')}</a>}
      <form onSubmit={e => { e.preventDefault(); void run(async () => { await api("/inbox/rules" + (editing.revision ? "/" + editing.id : ""), payload(editing), editing.revision ? "PUT" : "POST"); setEditing(null); await load(); }); }}><fieldset disabled={busy || !canCreate}>
        <label>{tr("Name")}<input required maxLength={200} value={editing.name} onChange={e => setEditing({ ...editing, name: e.target.value })} /></label>
        <label>{tr("Für Konto")}<select required disabled={editing.revision > 0} value={editing.account_id} onChange={e => setEditing({ ...editing, account_id: e.target.value, destination: null })}>{accounts.map(a => <option key={a.id} value={a.id}>{a.title} · {a.address}</option>)}</select></label>
        <label>{tr("Wenn")}<select value={editing.field} onChange={e => setEditing({ ...editing, field: e.target.value as Rule["field"] })}><option value="sender">{tr("Absender enthält")}</option><option value="subject">{tr("Betreff enthält")}</option><option value="attachment">{tr("Anhangname enthält")}</option></select></label>
        <label>{tr("Diesen Text")}<input required maxLength={300} value={editing.value} onChange={e => setEditing({ ...editing, value: e.target.value })} /></label>
        <label>{tr("Dann")}<select value={editing.action} onChange={e => setEditing({ ...editing, action: e.target.value as Rule["action"], destination: null,label:null })}><option value="move">{tr("In einen Mailordner verschieben")}</option><option value="important">{tr("Wichtig markieren")}</option><option value="label">{tr("Mit Label versehen")}</option><option value="snooze">{tr("Morgen um 09:00 vorlegen")}</option></select></label>
        {editing.action==='label'&&<label>{tr('Label')}<input required maxLength={100} value={editing.label||''} onChange={e=>setEditing({...editing,label:e.target.value})}/></label>}
        {editing.action === "move" && <label>{tr("Zielordner")}<select required value={editing.destination || ""} onChange={e => setEditing({ ...editing, destination: e.target.value })}><option value="">{tr("Ordner auswählen")}</option>{folders.map(f => <option key={f.id} value={f.id}>{f.name}</option>)}</select></label>}
        <label className="check"><input type="checkbox" checked={editing.enabled} onChange={e => setEditing({ ...editing, enabled: e.target.checked })} />{tr("Für neue Nachrichten aktivieren")}</label>
        <div className="li-notice" aria-live="polite">{preview || tr("Vorhandene Mails bleiben unverändert. Aktivierung und Änderungen beginnen mit künftig eintreffender Post.")}</div>
        <div className="inline-actions"><button type="button" onClick={() => void run(async () => { const result = await api<{ items: { subject: string }[]; inspected: number; has_more: boolean }>("/inbox/rules/preview", payload(editing)); setPreview(result.items.length + " " + tr("Treffer") + " · " + result.items.map(i => i.subject).join(" · ") + " · " + result.inspected + " " + tr("Mails geprüft. Keine Mail wurde verändert.") + (result.has_more ? " " + tr("Weitere Mails vorhanden.") : "")); })}>{tr("Vorschau testen")}</button>
          <button className="primary" disabled={!editing.account_id}>{tr("Regel speichern")}</button>{editing.revision > 0 && <button type="button" onClick={() => setConfirmDelete(true)}>{tr("Regel löschen")}</button>}</div>
        {confirmDelete && <div className="li-notice"><p>{tr("Diese Regel löschen? Bereits einsortierte Mails bleiben unverändert.")}</p><button type="button" onClick={() => void run(async () => { await api("/inbox/rules/" + editing.id + "?revision=" + editing.revision, undefined, "DELETE"); setEditing(null); await load(); })}>{tr("Löschen bestätigen")}</button></div>}
      </fieldset></form></section> : <>
      <div className="li-pagehead"><div><h2>{tr("Regeln")}</h2><p>{tr("Verständlich formuliert. Du bestimmst, was mit neuer Post geschieht.")}</p></div><button className="primary" disabled={busy || !canCreate || !accounts.length} onClick={() => edit()}><Plus size={16} />{tr("Neue Regel")}</button></div>
      {rows.map((r, index) => <div className="li-row" key={r.id}><label className="check"><input type="checkbox" aria-label={r.name + " " + tr("aktivieren")} checked={r.enabled} disabled={busy} onChange={e => { const enabled = e.target.checked; void run(async () => { await api("/inbox/rules/" + r.id, { ...payload(r), enabled }, "PUT"); await load(); }); }} /></label><div><strong>{r.name}</strong><p>{sentence(r)}</p><small>{accounts.find(a => a.id === r.account_id)?.title} · {tr(r.enabled ? "Aktiv" : "Pausiert")}</small>{r.last_error && <p className="error" role="status">{tr(r.last_error)}</p>}</div><button onClick={() => edit(r)}>{tr("Bearbeiten")}</button>{index > 0 && <button aria-label={r.name + " " + tr("früher ausführen")} disabled={busy} onClick={() => void run(async () => { const ids = rows.map(r => r.id); [ids[index - 1], ids[index]] = [ids[index], ids[index - 1]]; await api("/inbox/rules/order", { ids }); await load(); })}><ArrowUp size={16} /></button>}</div>)}
      {!rows.length && <p className="li-empty">{tr(accounts.length ? "Noch keine Regeln. Beginne mit einer konkreten Mail." : "Verbinde zuerst ein Mailkonto.")}</p>}
      <p className="muted">{tr("Regeln laufen von oben nach unten. Die Vorschau verändert keine Nachricht.")}</p>
    </>}
  </section>;
}
