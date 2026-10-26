import { useEffect, useRef, useState } from "react";
import { ArrowLeft, Clock, Mail, Pencil, Plus, Send, ShieldCheck, Paperclip, X, Download } from "lucide-react";
import { api, csrf } from "./api";
import { tr } from "./i18n";
import type { InboxAccount } from "./inbox-accounts";

export type MailDraft = {
  id: string; revision: number; account_id: string; recipients: string[]; cc: string[]; bcc: string[];
  subject: string; body: string; source_id?: string | null; sender_name?: string;
  attachments?:{id:string;name:string;size:number}[];
  state?: string; scheduled_at?: string | null; detail?: string;
};
type DraftSummary=Omit<MailDraft,"body">;
export type ComposeIntent = Partial<MailDraft> & { token: string; source_attachments?:{id:number;name:string;size:number}[] };
export const draftStatus: Record<string, string> = { pending: "Entwurf", queued:"Wartet auf Versand", scheduled: "Geplant", sending: "Wird gesendet", accepted: "Vom Mailserver angenommen", uncertain: "Versand unklar – im Postfach prüfen", declined: "Verworfen" };
const addresses = (value: string) => value.split(/[,;\n]/).map(s => s.trim()).filter(Boolean);
function formOf(d: MailDraft) { return { ...d, toText: d.recipients.join(", "), ccText: d.cc.join(", "), bccText: d.bcc.join(", ") }; }

export function InboxDrafts({ accounts, account, view, intent, canCreate, onDirty, onDetail, closeIntent }: {
  accounts: InboxAccount[]; account: string; view: string; intent: ComposeIntent | null; canCreate: boolean;
  onDirty: (value: boolean) => void; onDetail: (value: boolean) => void; closeIntent: () => void;
}) {
  const [rows, setRows] = useState<DraftSummary[]>([]), [selected, setSelected] = useState<MailDraft | null>(null);
  const [editor, setEditor] = useState<ReturnType<typeof formOf> | null>(null), [review, setReview] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [at, setAt] = useState("");
  const [uploading,setUploading]=useState(false),[fileQueue,setFileQueue]=useState<{id:string;file:File}[]>([]);
  const filePicker=useRef<HTMLInputElement>(null),uploadAbort=useRef<AbortController|null>(null);
  const [forwarded,setForwarded]=useState<Set<number>>(new Set());
  const importIntent=useRef(new Map<number,string>());
  const [more,setMore]=useState(false);
  const readGeneration=useRef(0),selectedRef=useRef(selected);selectedRef.current=selected;
  const pending = useRef(false), alive = useRef(true), title = useRef<HTMLInputElement>(null);
  useEffect(() => { alive.current = true; return () => { alive.current = false; uploadAbort.current?.abort(); }; }, []);
  useEffect(() => { onDirty(!!editor || busy); return () => onDirty(false); }, [editor, busy, onDirty]);
  useEffect(() => { onDetail(!!editor || !!selected); return () => onDetail(false); }, [editor, selected, onDetail]);
  async function load(older=false,poll=false) {
    const generation=++readGeneration.current,id=selectedRef.current?.id;
    const cursor=older?rows.at(-1)?.id:undefined;
    const data=await api<DraftSummary[]>("/inbox/drafts"+(cursor?"?before="+cursor:""));
    const selectedData=id?await api<MailDraft>("/inbox/drafts/"+id):null;
    if(alive.current&&generation===readGeneration.current&&(!poll||!pending.current)){
      setRows(old=>older?[...old,...data.filter(row=>!old.some(item=>item.id===row.id))]:data);setMore(data.length===100);
      setSelected(old=>old?.id===selectedData?.id?selectedData:old);
    }
  }
  async function act(fn: () => Promise<void>) {
    if (pending.current) return; readGeneration.current++; pending.current = true; setBusy(true); setError("");
    try { await fn(); } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { pending.current = false; if (alive.current) setBusy(false); }
  }
  useEffect(() => { void act(load); }, []);
  const pendingSend=rows.some(d=>["queued","sending"].includes(d.state||""))||["queued","sending"].includes(selected?.state||"");
  useEffect(()=>{if(!pendingSend)return;const timer=setInterval(()=>{if(!pending.current&&!document.hidden)void load(false,true).catch(e=>setError(e.message));},2000);return()=>clearInterval(timer);},[pendingSend]);
  useEffect(() => {
    if (!intent) return;
    const sender = accounts.find(a => a.id === (intent.account_id || account));
    setEditor(formOf({ id: crypto.randomUUID(), revision: 0, account_id: account, recipients: [], cc: [], bcc: [], subject: "",
      body: sender?.preferences.signature ? "\n\n" + sender.preferences.signature : "", ...intent }));
    setSelected(null); setReview(false); setAt(""); setError("");setForwarded(new Set());importIntent.current.clear();
  }, [intent?.token]);
  useEffect(() => { if (editor) title.current?.focus(); }, [editor?.id]);
  async function persist(value=editor) {
    if (!value) throw Error(tr("Kein offener Entwurf."));
    const { id, revision, account_id, subject, body, source_id } = value;
    return api<MailDraft>("/inbox/drafts" + (revision ? "/" + id : ""), { id, revision, account_id, subject, body,
      source_id: source_id || null, recipients: addresses(value.toText), cc: addresses(value.ccText), bcc: addresses(value.bccText) }, revision ? "PUT" : "POST");
  }
  async function save() {
    const data=await persist();
    setEditor(null); setSelected(data); setReview(true); closeIntent(); await load();
  }
  async function attach(queue=fileQueue) {
    const controller=new AbortController();uploadAbort.current=controller;setUploading(true);
    try{
      let draft=await persist();setEditor(formOf(draft));
      for(const item of queue){
        const response=await fetch("/api/inbox/drafts/"+draft.id+"/attachments/"+item.id+"?"+new URLSearchParams({revision:String(draft.revision),name:item.file.name,size:String(item.file.size)}),{
          method:"POST",headers:{"Content-Type":"application/octet-stream",...(csrf?{"X-Lumen-CSRF":csrf}:{})},body:item.file,signal:controller.signal});
        const data=await response.json();
        if(!response.ok)throw Error(typeof data.detail==="string"?data.detail:tr("Anhang konnte nicht gespeichert werden."));
        draft=data;setEditor(formOf(draft));setFileQueue(old=>old.filter(v=>v.id!==item.id));
      }
      await load();
    }catch(e){if(controller.signal.aborted)throw Error(tr("Upload unterbrochen. Bereits gespeicherte Anhänge bleiben erhalten."));throw e;}
    finally{uploadAbort.current=null;setUploading(false);}
  }
  function back() {
    if (editor && !confirm(tr("Ungespeicherte Eingaben verwerfen? Der gespeicherte Entwurf bleibt erhalten."))) return;
    setEditor(null); setFileQueue([]); setSelected(null); setReview(false); closeIntent(); setError("");
  }
  const visible = rows.filter(d => (!account || d.account_id === account) &&
    (view === "scheduled" ? d.state === "scheduled" : view === "sent" ? ["accepted", "uncertain", "sending", "queued"].includes(d.state || "") : ["pending", "declined"].includes(d.state || "")));
  const sender = accounts.find(a => a.id === (editor?.account_id || selected?.account_id));
  return <section className="li-drafts" aria-label={tr("Entwürfe und Versand")}>
    {error && <p className="error" role="alert">{error}</p>}
    {busy && <p role="status">{tr(uploading?"Anhänge werden hochgeladen …":"Entwurf wird gespeichert oder versendet …")}</p>}
    {uploading&&<button onClick={()=>uploadAbort.current?.abort()}>{tr("Hochladen abbrechen")}</button>}
    {editor ? <section className="li-editor">
      <button disabled={busy} onClick={back}><ArrowLeft size={16}/>{tr("Zur Post")}</button>
      <h2>{tr(editor.revision ? "Entwurf bearbeiten" : "Neue Nachricht")}</h2>
      {editor.revision?<p className="muted">{tr("Von")}: {sender?.address}</p>:<label>{tr("Absender")}<select value={editor.account_id} onChange={e=>{
        const before=accounts.find(a=>a.id===editor.account_id)?.preferences.signature||"",after=accounts.find(a=>a.id===e.target.value)?.preferences.signature||"";
        setEditor({...editor,account_id:e.target.value,body:before&&editor.body.endsWith(before)?editor.body.slice(0,-before.length)+after:editor.body});
      }}>{accounts.map(a=><option key={a.id} value={a.id}>{a.title} · {a.address}</option>)}</select></label>}
      <form onSubmit={e => { e.preventDefault(); void act(save); }}><fieldset disabled={busy || !canCreate}>
        <label>{tr("An · mehrere mit Komma trennen")}<input ref={title} value={editor.toText} maxLength={25500} onChange={e => setEditor({ ...editor, toText: e.target.value })}/></label>
        <div className="li-fields"><label>CC<input value={editor.ccText} maxLength={25500} onChange={e => setEditor({ ...editor, ccText: e.target.value })}/></label>
        <label>BCC<input value={editor.bccText} maxLength={25500} onChange={e => setEditor({ ...editor, bccText: e.target.value })}/></label></div>
        <label>{tr("Betreff")}<input value={editor.subject} maxLength={200} onChange={e => setEditor({ ...editor, subject: e.target.value })}/></label>
        <label>{tr("Nachricht")}<textarea rows={14} maxLength={60000} value={editor.body} onChange={e => setEditor({ ...editor, body: e.target.value })}/></label>
        {!!intent?.source_attachments?.length&&<div className="li-notice"><h3>{tr("Anhänge der Originalmail")}</h3><p>{tr("Wähle die Anhänge, die du mit dieser Nachricht weitergeben möchtest. Es werden eigene Kopien im Entwurf gespeichert.")}</p>{intent.source_attachments.map(a=><button type="button" key={a.id} disabled={forwarded.has(a.id)} onClick={()=>void act(async()=>{
          const current=await persist();setEditor(formOf(current));let operation=importIntent.current.get(a.id);if(!operation){operation=crypto.randomUUID();importIntent.current.set(a.id,operation);}
          const updated=await api<MailDraft>("/inbox/drafts/"+current.id+"/source-attachments/"+a.id,{revision:current.revision,source_id:current.source_id,operation_id:operation});
          setEditor(formOf(updated));setForwarded(old=>new Set([...old,a.id]));
        })}>{a.name} · {tr(forwarded.has(a.id)?"Übernommen":"Anhang übernehmen")}</button>)}</div>}
        <div className="li-attachments"><button type="button" onClick={()=>filePicker.current?.click()} disabled={!!fileQueue.length}><Paperclip size={16}/>{tr("Anhänge hinzufügen")}</button>
          <input hidden ref={filePicker} type="file" multiple aria-label={tr("Anhänge auswählen")} onChange={e=>{const queue=Array.from(e.target.files||[]).map(file=>({id:crypto.randomUUID(),file}));e.target.value="";setFileQueue(queue);if(queue.length)void act(()=>attach(queue));}}/>
          {!!fileQueue.length&&!uploading&&<div className="li-notice"><p>{fileQueue.length} {tr("Anhänge noch nicht übertragen")}</p><button type="button" onClick={()=>void act(()=>attach())}>{tr("Übertragung erneut versuchen")}</button><button type="button" onClick={()=>setFileQueue([])}>{tr("Auswahl aufheben")}</button></div>}
          {!!editor.attachments?.length&&<details open={editor.attachments.length<=3}><summary>{editor.attachments.length} {tr("Anhänge")}</summary>{editor.attachments.map(a=><div className="li-row" key={a.id}><span>{a.name}</span><button type="button" aria-label={tr("Anhang entfernen")+": "+a.name} onClick={()=>void act(async()=>{const current=await persist();const changed=await api<MailDraft>("/inbox/drafts/"+current.id+"/attachments/"+a.id+"?revision="+current.revision,undefined,"DELETE");setEditor(formOf(changed));})}><X size={15}/></button></div>)}</details>}
        </div>
        <p className="muted">{tr("Speichern versendet nichts. Du prüfst die fertige Nachricht anschließend.")}</p>
        <div className="inline-actions"><button className="primary"><ShieldCheck size={16}/>{tr("Speichern und prüfen")}</button><button type="button" onClick={back}>{tr("Abbrechen")}</button></div>
      </fieldset></form>
    </section> : selected ? <section className="li-editor li-mail-detail">
      <button disabled={busy} onClick={back}><ArrowLeft size={16}/>{tr("Zur Übersicht")}</button>
      <p className="li-eyebrow">{tr(draftStatus[selected.state || "pending"] || selected.state || "")}</p>
      <h2>{selected.subject || tr("Ohne Betreff")}</h2>
      <dl className="li-mail-meta"><dt>{tr("Von")}</dt><dd>{selected.sender_name} {sender?.address}</dd><dt>{tr("An")}</dt><dd>{selected.recipients.join(", ") || "—"}</dd>
      {!!selected.cc.length && <><dt>CC</dt><dd>{selected.cc.join(", ")}</dd></>}{!!selected.bcc.length && <><dt>BCC</dt><dd>{selected.bcc.join(", ")}</dd></>}</dl>
      <div className="inbox-body">{selected.body || tr("Noch kein Nachrichtentext.")}</div>
      {!!selected.attachments?.length&&<div className="li-attachments"><h3>{tr("Anhänge")}</h3>{selected.attachments.map(a=><a key={a.id} href={"/api/inbox/drafts/"+selected.id+"/attachments/"+a.id} download><Download size={16}/>{a.name}</a>)}</div>}
      {selected.state==="queued"&&<div className="li-notice"><p role="status">{tr("Der Versand läuft im Hintergrund. Du kannst in Inbox weiterarbeiten.")}</p><button disabled={busy} onClick={()=>void act(async()=>{setSelected(await api("/inbox/drafts/"+selected.id+"/cancel",{revision:selected.revision}));await load();})}>{tr("Versand aufheben, solange er noch nicht begonnen hat")}</button></div>}
      {selected.detail && <p role="status" className="li-notice">{tr(selected.detail)}</p>}
      {selected.state === "pending" && <div className="li-form-section">
        <div className="inline-actions"><button disabled={busy || !canCreate} onClick={() => { setEditor(formOf(selected)); setReview(false); }}><Pencil size={16}/>{tr("Bearbeiten")}</button>
        <button disabled={busy || !canCreate} onClick={() => void act(async () => { await api("/inbox/drafts/" + selected.id + "/decline", { revision: selected.revision }); setSelected(null); await load(); })}>{tr("Verwerfen")}</button>
        {!review && <button className="primary" disabled={busy || !canCreate} onClick={() => setReview(true)}><ShieldCheck size={16}/>{tr("Versand prüfen")}</button>}</div>
        {review && <div className="li-notice"><h3>{tr("Diese Nachricht freigeben")}</h3><p>{tr("Empfänger und Inhalt oben werden unverändert versendet. CC ist sichtbar, BCC bleibt verborgen.")}</p>
          <label>{tr("Später senden (optional)")}<input type="datetime-local" value={at} onChange={e => setAt(e.target.value)}/></label>
          <button className="primary" disabled={busy || !selected.recipients.length || !selected.subject.trim() || !selected.body.trim()} onClick={() => void act(async () => {
            const value = await api<MailDraft>("/inbox/drafts/" + selected.id + "/approve", { revision: selected.revision, send_at: at ? new Date(at).toISOString() : null });
            setSelected(value); setReview(false); await load();
          })}><Send size={16}/>{tr(at ? "Geplanten Versand bestätigen" : "Jetzt senden bestätigen")}</button></div>}
      </div>}
      {selected.state === "scheduled" && <div className="li-notice"><p><Clock size={16}/> {tr("Versand am")} {new Date(selected.scheduled_at!).toLocaleString()}</p><button disabled={busy} onClick={() => void act(async () => { setSelected(await api("/inbox/drafts/" + selected.id + "/cancel", { revision: selected.revision })); await load(); })}>{tr("Geplanten Versand aufheben")}</button></div>}
      {selected.state === "accepted" && <p className="muted">{tr("Der Mailserver hat die Nachricht angenommen. Eine Zustellung beim Empfänger wird dadurch nicht bestätigt.")}</p>}
    </section> : <>
      <div className="li-pagehead"><div><h2>{tr(view === "scheduled" ? "Geplant" : view === "sent" ? "Versandverlauf" : "Entwürfe")}</h2><p>{tr("Deine Nachrichten und die von Lumen vorbereiteten Entwürfe.")}</p></div>
      <button disabled={busy} onClick={() => void act(load)}>{tr("Aktualisieren")}</button></div>
      {visible.map(d => <button className="li-draft-row" key={d.id} onClick={() => void act(async()=>{setSelected(await api<MailDraft>("/inbox/drafts/"+d.id));setReview(false);setAt("");})}><Mail size={18}/><span><strong>{d.subject || tr("Ohne Betreff")}</strong><small>{d.recipients.join(", ") || tr("Empfänger noch offen")}</small></span><span>{tr(draftStatus[d.state || ""] || "")}</span></button>)}
      {more&&<button disabled={busy} onClick={()=>void act(()=>load(true))}>{tr("Mehr laden")}</button>}
      {!visible.length && <p className="li-empty">{tr(view === "scheduled" ? "Keine geplanten Nachrichten." : view === "sent" ? "Noch kein Versand aus Lumen." : "Keine Entwürfe. Beginne eine neue Nachricht.")}</p>}
      {canCreate && account && <button onClick={() => { setEditor(formOf({ id: crypto.randomUUID(), revision: 0, account_id: account, recipients: [], cc: [], bcc: [], subject: "", body: accounts.find(a => a.id === account)?.preferences.signature || "" })); setReview(false); }}><Plus size={16}/>{tr("Neue Nachricht")}</button>}
    </>}
  </section>;
}
