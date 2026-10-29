import { useEffect, useRef, useState } from "react";
import { ArrowLeft, Mail, Plus, Search, Star } from "lucide-react";
import { api } from "./api";
import {InboxContactSources} from "./inbox-contact-sources";
import type {InboxAccount} from "./inbox-accounts";
import {InboxRecipientGroups} from "./inbox-recipient-groups";
import { tr } from "./i18n";
import type { InboxScope } from "./inbox-chat";

type Contact = { id: string; revision: number; name: string; email: string; organization: string; phone: string; note: string; favorite: boolean };
const blank = (): Contact => ({ id: crypto.randomUUID(), revision: 0, name: "", email: "", organization: "", phone: "", note: "", favorite: false });

export function InboxContacts({ accounts,canCreate, onDirty, onContext, compose }: { accounts:InboxAccount[];canCreate: boolean; onDirty: (dirty: boolean) => void; onContext:(scope:InboxScope)=>void; compose: (email: string) => void }) {
  const [discovered,setDiscovered]=useState<{id:string;name:string;email:string;source:string;reference_id?:string}[]>([]),[limited,setLimited]=useState(false),[peopleRevision,setPeopleRevision]=useState(0);
  const [groupDirty,setGroupDirty]=useState(false);
  const [rows, setRows] = useState<Contact[]>([]), [next, setNext] = useState<string | null>(null);
  const [query, setQuery] = useState(""), [editing, setEditing] = useState<Contact | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [confirmDelete, setConfirmDelete] = useState(false);
  const generation = useRef(0), field = useRef<HTMLInputElement>(null);
  useEffect(()=>onContext(editing?.revision?{area:"contacts",resource:editing.id,title:editing.name}:{area:"contacts"}),[editing?.id,editing?.revision,onContext]);
  useEffect(() => { onDirty(!!editing||groupDirty); return () => onDirty(false); }, [editing,groupDirty, onDirty]);
  useEffect(() => { if (editing) field.current?.focus(); }, [editing?.id]);
  async function run(fn: () => Promise<void>) {
    if (busy) return; setBusy(true); setError("");
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function load(cursor?: string) {
    const token = ++generation.current;
    const result: { items: Contact[]; next: string | null } = await api("/inbox/contacts?search=" + encodeURIComponent(query) + (cursor ? "&after=" + cursor : ""));
    if (token !== generation.current) return;
    setRows(old => cursor ? [...old, ...result.items] : result.items); setNext(result.next);
  }
  useEffect(() => {
    const timer = setTimeout(() => { void load().catch(e => setError((e as Error).message)); }, 150);
    return () => { clearTimeout(timer); generation.current++; };
  }, [query]);
  useEffect(()=>{const c=new AbortController();const timer=setTimeout(()=>void api<{items:typeof discovered;limited:boolean}>('/inbox/contacts/discovered?query='+encodeURIComponent(query),undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted){setDiscovered(value.items);setLimited(value.limited);}}).catch(e=>{if(!c.signal.aborted)setError(e.message);}),150);return()=>{clearTimeout(timer);c.abort();};},[query,peopleRevision]);
  function edit(c: Contact) { setEditing({ ...c }); setConfirmDelete(false); setError(""); }
  return <section aria-label={tr("Kontakte")}>
    {error && <p role="alert" className="error">{error}</p>}
    {editing ? <section className="li-editor"><button disabled={busy} onClick={() => setEditing(null)}><ArrowLeft size={16} />{tr("Zur Kontaktübersicht")}</button><h2>{tr(editing.revision ? "Kontakt bearbeiten" : "Neuer Kontakt")}</h2>
      <form onSubmit={e => { e.preventDefault(); void run(async () => { await api("/inbox/contacts" + (editing.revision ? "/" + editing.id : ""), editing, editing.revision ? "PUT" : "POST"); setEditing(null); await load(); }); }}><fieldset disabled={busy || !canCreate}>
        <label>{tr("Name")}<input ref={field} required maxLength={200} value={editing.name} onChange={e => setEditing({ ...editing, name: e.target.value })} /></label>
        <label>{tr("E-Mail-Adresse")}<input required type="email" maxLength={254} value={editing.email} onChange={e => setEditing({ ...editing, email: e.target.value })} /></label>
        <label>{tr("Organisation")}<input maxLength={300} value={editing.organization} onChange={e => setEditing({ ...editing, organization: e.target.value })} /></label>
        <label>{tr("Telefon")}<input type="tel" maxLength={100} value={editing.phone} onChange={e => setEditing({ ...editing, phone: e.target.value })} /></label>
        <label>{tr("Notiz")}<textarea rows={5} maxLength={12000} value={editing.note} onChange={e => setEditing({ ...editing, note: e.target.value })} /></label>
        <label className="check"><input type="checkbox" checked={editing.favorite} onChange={e => setEditing({ ...editing, favorite: e.target.checked })} />{tr("Als Favorit merken")}</label>
        <div className="inline-actions"><button className="primary">{tr("Kontakt speichern")}</button>{editing.revision > 0 && <button type="button" onClick={() => setConfirmDelete(true)}>{tr("Kontakt löschen")}</button>}</div>
        {confirmDelete && <div className="li-notice"><p>{tr("Diesen Kontakt aus Lumen löschen?")}</p><button type="button" onClick={() => void run(async () => { await api("/inbox/contacts/" + editing.id + "?revision=" + editing.revision, undefined, "DELETE"); setEditing(null); await load(); })}>{tr("Löschen bestätigen")}</button></div>}
      </fieldset></form></section> : <>
      <div className="li-pagehead"><div><h2>{tr("Kontakte")}</h2><p>{tr("Menschen, mit denen du in Verbindung bleibst.")}</p></div><button className="primary" disabled={busy || !canCreate||groupDirty} onClick={() => edit(blank())}><Plus size={16} />{tr("Neuer Kontakt")}</button></div>
      <InboxRecipientGroups canCreate={canCreate} onDirty={setGroupDirty}/><InboxContactSources accounts={accounts} canCreate={canCreate&&!groupDirty} changed={()=>setPeopleRevision(v=>v+1)}/>
      <label className="li-search"><Search size={17} /><input type="search" aria-label={tr("Kontakte durchsuchen")} placeholder={tr("Name, Adresse oder Organisation")} value={query} onChange={e => setQuery(e.target.value)} /></label>
      {rows.map(c => <div className="li-row" key={c.id}><span className="li-avatar" aria-hidden="true">{c.name.split(" ").map(v => v[0]).slice(0, 2).join("")}</span><div><strong>{c.name} {c.favorite && <Star size={14} aria-label={tr("Favorit")} />}</strong><p>{c.organization}<br />{c.email}</p></div><div className="li-row-actions"><button disabled={groupDirty} onClick={() => compose(c.email)}><Mail size={16} />{tr("Schreiben")}</button><button disabled={groupDirty} onClick={() => edit(c)}>{tr("Bearbeiten")}</button></div></div>)}
      {!rows.length&&!discovered.length && <p className="li-empty">{tr(query ? "Keine passenden Kontakte." : "Noch keine Kontakte. Lege deinen ersten Kontakt an.")}</p>}
      {!!discovered.length&&<><h3 className="li-form-section">{tr('Aus deinen Verbindungen')}</h3><p className="muted">{tr('Aus abgeglichener Korrespondenz und optionalen Anbieter-Kontakten. Eigene Kontakte werden nicht automatisch angelegt.')}</p>{discovered.map(person=><div className="li-row" key={person.id}><div><strong>{person.name}</strong><p>{person.email}<br/><small>{tr(person.source==='google'?'Google-Kontakte':'Aus Mailheadern')}</small></p></div><div className="li-row-actions"><button disabled={groupDirty} onClick={()=>compose(person.email)}><Mail size={16}/>{tr('Schreiben')}</button>{person.reference_id&&<a className="button" href={'?app=inbox&mail='+person.reference_id}>{tr('Originalmail')}</a>}</div></div>)}</>}
      {limited&&<p className="muted">{tr('Die Vorschläge sind begrenzt. Suche nach einer Person, um weitere Treffer zu finden.')}</p>}
      {next && <button disabled={busy} onClick={() => void run(() => load(next))}>{tr("Mehr laden")}</button>}
    </>}
  </section>;
}
