import { useEffect, useMemo, useRef, useState } from "react";
import { Archive, ArrowLeft, Clock, Download, FolderInput, Mail, MailOpen, MoreHorizontal, RefreshCw, Reply, ReplyAll, Search, Star, Trash2, Forward } from "lucide-react";
import { api } from "./api";
import { tr,locale } from "./i18n";
import type { InboxAccount } from "./inbox-accounts";
import type { ComposeIntent } from "./inbox-drafts";
import type { InboxPreferencesValue } from "./inbox-preferences";
import { InboxHandoff, type InboxHandoffTarget } from "./inbox-handoff";
import { InboxAttachment } from "./inbox-attachment";
import { ContextTranslation } from "./context-translation";
import { InboxMailBody } from "./inbox-mail-body";
import { PhotoThumbnailCache } from "./photo-thumbnail-cache";

export type InboxMessage = {
  reference_id: string; reference_revision: number; account_id: string; folder: string; uid: number; validity: string;
  subject: string; sender: string; sent: string; to: string; cc?: string; body?: string; body_html?: string; truncated?: boolean;
  unread?: boolean; favorite: boolean; snoozed_until: string | null; followup_at: string | null; wait_for_reply: boolean;
  external_images?: {src:string;alt:string}[];
  attachments?: { id: number; name: string; size: number }[];
};
type Folder = { id: string; name: string };
type Receipt = { id: string; state: string; results: InboxMessage[]; detail: string };
type MailAnalysis = {id:string;task_id:string;purpose:"summary"|"reply"|"steps";state:string;result:string|null;error:string|null};
const mailDate=(value:string,detail=false)=>{const date=new Date(value);return Number.isNaN(date.getTime())?value:date.toLocaleString(locale(),detail?{dateStyle:"medium",timeStyle:"short"}:{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});};
const boxNames: Record<string, string> = { inbox: "Posteingang", favorites: "Favoriten", later: "Später", waiting: "Warten auf Antwort", archive: "Archiv", trash: "Papierkorb", spam: "Spam", sent: "Gesendet" };

export function InboxMail({ account, box, embedded, canCreate, onCompose, onDetail, onBusy, onMaterial, initialReference, onSelected }: {
  account: InboxAccount | undefined; box: string; embedded: boolean; canCreate: boolean;
  initialReference?: string | null; onSelected?:(id:string|null)=>void;
  onCompose: (intent: ComposeIntent) => void; onDetail: (value: boolean) => void; onBusy: (value: boolean) => void;
  onMaterial: (kind: "task" | "event", message: InboxMessage) => void;
}) {
  const [rows, setRows] = useState<InboxMessage[]>([]), [folders, setFolders] = useState<Folder[]>([]);
  const [selected, setSelected] = useState<InboxMessage | null>(null), [marked, setMarked] = useState<Set<string>>(new Set());
  const [next, setNext] = useState<number | string | null>(null), [query, setQuery] = useState(""), [search, setSearch] = useState("");
  const [folder, setFolder] = useState("INBOX"), [target, setTarget] = useState(""), [chooser, setChooser] = useState(false);
  const [busy, setBusy] = useState(false), [reading, setReading] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [organizing, setOrganizing] = useState(false), [snooze, setSnooze] = useState(""), [followup, setFollowup] = useState(""), [waiting, setWaiting] = useState(false);
  const [preferences,setPreferences]=useState<InboxPreferencesValue|null>(null),[showImages,setShowImages]=useState(false);
  const [attachment,setAttachment]=useState<{id:number;name:string}|null>(null);
  const [handoff,setHandoff]=useState<{target:InboxHandoffTarget;analysis?:string}|null>(null);
  const [analyses,setAnalyses]=useState<MailAnalysis[]>([]),[analysisError,setAnalysisError]=useState("");
  const [analysisRefresh,setAnalysisRefresh]=useState(0);
  const folderAccount=useRef<string|null>(null);
  const initialHandled=useRef<string|null>(null);
  const analysisIntent=useRef<{message:string;purpose:string;operation_id:string}|null>(null);
  const generation = useRef(0), selection = useRef(0), pending = useRef(false);
  const images = useMemo(() => new PhotoThumbnailCache(), [account?.id]);
  useEffect(() => () => images.clear(), [images]);
  const organized = ["favorites", "later", "waiting"].includes(box);
  const chosenFolder = box === "inbox" ? folder : box === "provider" ? folder : account?.preferences[(box + "_folder") as keyof InboxAccount["preferences"]] || "";
  useEffect(()=>{
    const c=new AbortController();let timer:ReturnType<typeof setTimeout>|undefined;setAnalyses([]);setAnalysisError("");
    if(!selected?.reference_id)return ()=>c.abort();
    const read=async()=>{try{
      const rows=await api<MailAnalysis[]>("/inbox/messages/"+selected.reference_id+"/analyses",undefined,undefined,c.signal);
      if(c.signal.aborted)return;setAnalyses(rows);
      timer=setTimeout(()=>{if(!document.hidden)void read();else timer=setTimeout(()=>void read(),30000);},rows.some(r=>["queued","running"].includes(r.state))?2000:30000);
    }catch(e){if(!c.signal.aborted)setAnalysisError((e as Error).message);}};
    void read();return()=>{c.abort();clearTimeout(timer);};
  },[selected?.reference_id,analysisRefresh]);
  useEffect(()=>{const c=new AbortController();void api<InboxPreferencesValue>("/inbox/preferences",undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setPreferences(v);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[]);
  useEffect(()=>{if(!preferences?.poll_minutes)return;const timer=setInterval(()=>{if(!document.hidden&&!pending.current)void act(()=>load());},preferences.poll_minutes*60000);return()=>clearInterval(timer);},[preferences?.poll_minutes,account?.id,box,chosenFolder,search]);
  useEffect(()=>setShowImages(!!preferences?.load_images),[selected?.reference_id,preferences?.load_images]);
  useEffect(() => { onDetail(!!selected); return () => onDetail(false); }, [selected, onDetail]);
  useEffect(() => { onBusy(busy); return () => onBusy(false); }, [busy, onBusy]);
  async function load(cursor?: number | string, signal?: AbortSignal) {
    if (!account) { setRows([]); setNext(null); return; }
    const token = ++generation.current;
    let items: InboxMessage[], more: typeof next;
    if (organized) {
      const page = await api("/inbox/organized?view=" + box + (cursor ? "&after=" + cursor : ""), undefined, undefined, signal);
      items = page.items.filter((m: InboxMessage) => m.account_id === account.id); more = page.next;
    } else {
      if (!chosenFolder) { setRows([]); setNext(null); return; }
      const page = await api("/inbox/accounts/" + account.id + "/messages?folder=" + encodeURIComponent(String(chosenFolder)) +
        (cursor ? "&before=" + cursor : "") + (search ? "&search=" + encodeURIComponent(search) : ""), undefined, undefined, signal);
      items = page.messages; more = page.before;
    }
    if (signal?.aborted || token !== generation.current) return;
    setRows(old => cursor ? [...old, ...items.filter(m => !old.some(o => o.reference_id === m.reference_id))] : items.map(m=>({...old.find(o=>o.reference_id===m.reference_id),...m}))); setNext(more);
  }
  async function act(fn: () => Promise<void>) {
    if (pending.current) return; pending.current = true; setBusy(true); setError(""); setNotice("");
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { pending.current = false; setBusy(false); }
  }
  useEffect(() => {
    const c = new AbortController(); ++selection.current; setSelected(null); setMarked(new Set()); setRows([]); setNext(null); setError(""); setNotice("");
    setBusy(true);
    void (async()=>{
      if(account&&folderAccount.current!==account.id){
        const result=await api("/inbox/accounts/"+account.id+"/folders",undefined,undefined,c.signal);
        if(c.signal.aborted)return;
        setFolders(result.folders);folderAccount.current=account.id;
        if(result.truncated)setNotice(tr("Die Ordnerliste wurde begrenzt. Weitere Ordner im Mailprogramm verwalten."));
      }
      await load(undefined,c.signal);
    })().then(()=>{if(!c.signal.aborted&&initialReference&&account&&initialHandled.current!==initialReference){initialHandled.current=initialReference;void open({reference_id:initialReference} as InboxMessage);}}).catch(e => { if (!c.signal.aborted) setError(e.message); }).finally(() => { if (!c.signal.aborted) setBusy(false); });
    return () => { c.abort(); generation.current++; selection.current++; };
  }, [account?.id, box, chosenFolder, search, initialReference]);
  function update(items: InboxMessage[]) {
    setRows(old => old.map(r => items.find(m => m.reference_id === r.reference_id) || r));
    setSelected(old => old ? { ...old, ...items.find(m => m.reference_id === old.reference_id) } : null);
  }
  async function change(action: string, items = rows.filter(m => marked.has(m.reference_id)), destination?: string) {
    for (let i = 0; i < items.length; i += 200) {
      const result = await api<Receipt>("/inbox/messages/actions", { operation_id: crypto.randomUUID(), action,
        messages: items.slice(i, i + 200).map(m => ({ id: m.reference_id, revision: m.reference_revision })), ...(destination ? { destination } : {}) });
      update(result.results);
      if (result.state !== "accepted") throw Error(result.detail || tr("Ausführung unklar. Postfach neu laden. Die Aktion wird nicht automatisch wiederholt."));
      if (action === "move") {
        const moved = new Set(result.results.map(m => m.reference_id));
        setRows(old => old.filter(m => !moved.has(m.reference_id))); setSelected(old => old && moved.has(old.reference_id) ? null : old);
      }
    }
    setMarked(new Set()); setChooser(false); setNotice(tr("Auswahl aktualisiert."));
  }
  async function open(item: InboxMessage) {
    const token = ++selection.current; setSelected(item); setReading(true); setOrganizing(false); setHandoff(null); setError("");
    try {
      let message = rows.find(row=>row.reference_id===item.reference_id && row.body!==undefined) || await api<InboxMessage>("/inbox/messages/" + item.reference_id);
      if (token !== selection.current) return;
      setSelected(message); update([message]);onSelected?.(message.reference_id);
      if (message.unread) {
        const result = await api<Receipt>("/inbox/messages/actions", { operation_id: crypto.randomUUID(), action: "read", messages: [{ id: message.reference_id, revision: message.reference_revision }] });
        if (token === selection.current && result.state === "accepted") update(result.results);
      }
    } catch (e) { if (token === selection.current) setError((e as Error).message); }
    finally { if (token === selection.current) setReading(false); }
  }
  const visible = rows.filter(m => (box !== "inbox" || !m.snoozed_until || new Date(m.snoozed_until) <= new Date()) &&
    (!organized || !query || (m.subject + " " + m.sender).toLocaleLowerCase().includes(query.toLocaleLowerCase())));
  const allMarked = !!visible.length && visible.every(m => marked.has(m.reference_id));
  function startOrganizing() {
    if (!selected) return;
    const local = (v: string | null) => v ? new Date(new Date(v).getTime() - new Date(v).getTimezoneOffset() * 60000).toISOString().slice(0, 16) : "";
    setSnooze(local(selected.snoozed_until)); setFollowup(local(selected.followup_at)); setWaiting(selected.wait_for_reply); setOrganizing(true);
  }
  const selectedItems = rows.filter(m => marked.has(m.reference_id));
  return <section aria-label={tr("Post")} className="li-mail">
    {error && <p role="alert" className="error">{error}</p>}{notice && <p role="status" className="li-notice">{notice}</p>}
    <div className="li-mail-tools"><h2>{tr(boxNames[box] || "Mailordner")}</h2><button disabled={busy || !account} onClick={() => void act(() => load())}><RefreshCw size={16}/>{tr("Aktualisieren")}</button></div>
    <div className="li-mail-search"><form onSubmit={e => { e.preventDefault(); setSearch(query.trim()); }}><label className="li-search"><Search size={17}/><input type="search" aria-label={tr("Post durchsuchen")} placeholder={tr(organized ? "In dieser Liste suchen" : "Im gesamten Mailordner suchen")} maxLength={300} value={query} onChange={e => setQuery(e.target.value)}/></label>{!organized && <button disabled={busy}>{tr("Suchen")}</button>}</form>
      <label>{tr("Mailordner")}<select value={folder} disabled={busy} onChange={e => setFolder(e.target.value)}>{!folders.length && <option value="INBOX">{tr("Posteingang")}</option>}{folders.map(f => <option key={f.id} value={f.id}>{f.name}</option>)}</select></label></div>
    {!account && <p className="li-empty">{tr("Füge unter Konten dein Mailkonto hinzu.")}</p>}
    {account && !organized && !chosenFolder && <p className="li-notice">{tr("Diesem Bereich ist noch kein Mailordner zugeordnet. Wähle ihn unter Konten → Ordnerzuordnung.")}</p>}
    {!!rows.length && <div className="li-selection"><label className="check"><input type="checkbox" checked={allMarked} disabled={busy} onChange={e => setMarked(e.target.checked ? new Set(visible.map(m => m.reference_id)) : new Set())}/>{tr("Alle geladenen auswählen")}</label>
      {!!marked.size && <><span>{marked.size} {tr("ausgewählt")}</span><button disabled={busy} onClick={() => void act(() => change("read"))}><MailOpen size={16}/>{tr("Gelesen")}</button><button disabled={busy} onClick={() => void act(() => change("unread"))}><Mail size={16}/>{tr("Ungelesen")}</button><button disabled={busy} onClick={() => setChooser(!chooser)}><FolderInput size={16}/>{tr("Verschieben")}</button>
      <button disabled={busy || !account?.preferences.archive_folder} onClick={() => void act(() => change("move", selectedItems, account?.preferences.archive_folder || undefined))}><Archive size={16}/>{tr("Archiv")}</button>
      <button disabled={busy || !account?.preferences.trash_folder} onClick={() => void act(() => change("move", selectedItems, account?.preferences.trash_folder || undefined))}><Trash2 size={16}/>{tr("Papierkorb")}</button></>}
    </div>}
    {chooser && <div className="li-notice"><label>{tr("Zielordner")}<select value={target} onChange={e => setTarget(e.target.value)}><option value="">{tr("Ordner wählen")}</option>{folders.map(f => <option value={f.id} key={f.id}>{f.name}</option>)}</select></label><button disabled={busy || !target || !marked.size} onClick={() => void act(() => change("move", selectedItems, target))}>{tr("Auswahl verschieben")}</button></div>}
    <div className="inbox-columns li-mail-columns">
      <section className="panel inbox-list" aria-label={tr("Nachrichtenliste")}>
        {busy && <p role="status">{tr("Postfach wird aktualisiert …")}</p>}
        {visible.map(m => <div className={"li-message-row" + (m.reference_id === selected?.reference_id ? " active" : "")} key={m.reference_id}>
          <input type="checkbox" aria-label={tr("Auswählen") + ": " + m.subject} checked={marked.has(m.reference_id)} disabled={busy} onChange={e => setMarked(old => { const result = new Set(old); e.target.checked ? result.add(m.reference_id) : result.delete(m.reference_id); return result; })}/>
          <button className="li-message-open" aria-pressed={selected?.reference_id === m.reference_id} disabled={busy} onClick={() => void open(m)}><span title={m.sender}>{m.sender.replace(/\s*<[^>]+>\s*$/, "") || m.sender}</span><strong title={m.subject} className={m.unread ? "unread" : ""}>{m.subject || tr("Ohne Betreff")}</strong><small>{mailDate(m.sent)}</small></button>
          <button className="li-icon" aria-label={tr(m.favorite ? "Favorit aufheben" : "Als Favorit markieren")} disabled={busy} onClick={() => void act(() => change(m.favorite ? "unstar" : "star", [m]))}><Star size={15} fill={m.favorite ? "currentColor" : "none"}/></button>
        </div>)}
        {!busy && !visible.length && account && <p className="li-empty">{tr(search ? "Keine passenden Nachrichten." : "Hier sind keine Nachrichten.")}</p>}
        {next !== null && <button disabled={busy} onClick={() => void act(() => load(next))}>{tr("Mehr laden")}</button>}
      </section>
      <section className="panel inbox-reading" aria-label={tr("Nachricht")}>
        {selected ? <><button className="li-mobile-back" onClick={() => { selection.current++; setSelected(null);onSelected?.(null); }}><ArrowLeft size={16}/>{tr("Nachrichten")}</button>
          <h2>{selected.subject || tr("Ohne Betreff")}</h2><dl className="li-mail-meta"><dt>{tr("Von")}</dt><dd>{selected.sender}</dd><dt>{tr("An")}</dt><dd>{selected.to}</dd>{selected.cc && <><dt>CC</dt><dd>{selected.cc}</dd></>}<dt>{tr("Datum")}</dt><dd>{mailDate(selected.sent,true)}</dd></dl>
          <div className="li-message-actions">{([["reply", "Antworten", Reply], ["reply_all", "Allen antworten", ReplyAll], ["forward", "Weiterleiten", Forward]] as const).map(([mode, label, Icon]) => <button key={mode} disabled={busy || reading || !canCreate} onClick={() => void act(async () => { const values = await api("/inbox/messages/" + selected.reference_id + "/compose?mode=" + mode); onCompose({ ...values, token: crypto.randomUUID() }); })}><Icon size={16}/>{tr(label)}</button>)}
          <button disabled={busy || reading} onClick={startOrganizing}><Clock size={16}/>{tr("Später / Nachfassen")}</button>
          <details><summary><MoreHorizontal size={16}/>{tr("Mehr")}</summary><button onClick={() => onMaterial("task", selected)}>{tr("Aufgabe daraus erstellen")}</button><button onClick={() => onMaterial("event", selected)}>{tr("Termin daraus erstellen")}</button>{([["note","In Notes speichern"],["project","Im Projekt verknüpfen"],["project_task","Projektaufgabe erstellen"],["conversation","Mit Lumen besprechen"]] as const).map(([target,label])=><button key={target} disabled={busy||reading||!canCreate} onClick={()=>setHandoff({target})}>{tr(label)}</button>)}</details></div>
          {organizing && <form className="li-notice" onSubmit={e => { e.preventDefault(); void act(async () => {
            const result = await api<InboxMessage>("/inbox/messages/" + selected.reference_id, { revision: selected.reference_revision, snoozed_until: snooze ? new Date(snooze).toISOString() : null, followup_at: followup ? new Date(followup).toISOString() : null, wait_for_reply: waiting }, "PATCH"); update([result]); setOrganizing(false);
          }); }}><label>{tr("Bis dahin zurückstellen")}<input type="datetime-local" value={snooze} onChange={e => setSnooze(e.target.value)}/></label><label>{tr("Nachfassen am")}<input type="datetime-local" value={followup} onChange={e => setFollowup(e.target.value)}/></label><label className="check"><input type="checkbox" checked={waiting} onChange={e => setWaiting(e.target.checked)}/>{tr("Ich warte auf eine Antwort")}</label><div className="inline-actions"><button disabled={busy}>{tr("Merken")}</button><button type="button" onClick={() => setOrganizing(false)}>{tr("Abbrechen")}</button></div></form>}
          {reading ? <p role="status">{tr("Nachricht wird geladen …")}</p> : <>{!!selected.external_images?.length&&!showImages&&<p className="li-mail-image-control"><button onClick={()=>setShowImages(true)}>{tr("Externe Bilder für diese Nachricht laden")}</button></p>}{!embedded ? <ContextTranslation canCreate={canCreate} source={selected.subject}><InboxMailBody html={selected.body_html} text={selected.body} images={selected.external_images || []} message={selected.reference_id} showImages={showImages} cache={images}/></ContextTranslation> : <InboxMailBody html={selected.body_html} text={selected.body} images={selected.external_images || []} message={selected.reference_id} showImages={showImages} cache={images}/ >}{selected.truncated && <p className="muted">{tr("Sehr langer Nachrichtentext wurde gekürzt. Das Original bleibt im Postfach erhalten.")}</p>}
          {!!selected.attachments?.length && <div className="li-attachments"><h3>{tr("Anhänge")}</h3>{selected.attachments.map(a => <div key={a.id} className="li-row"><button disabled={busy||reading||!canCreate} onClick={()=>setAttachment(a)}>{a.name} · {tr("Öffnen / Ablegen")}</button><a className="button" href={"/api/inbox/accounts/" + selected.account_id + "/messages/" + selected.uid + "/attachments/" + a.id + "?validity=" + selected.validity + "&folder=" + encodeURIComponent(selected.folder)} download><Download size={16}/>{a.name} <small title={tr("Übertragungsgröße beim Mailanbieter")}>≈ {new Intl.NumberFormat(undefined, { style: "unit", unit: a.size<1024?"byte":a.size<1024**2?"kilobyte":"megabyte", maximumFractionDigits: 1 }).format(a.size/(a.size<1024?1:a.size<1024**2?1024:1024**2))}</small></a></div>)}</div>}
          <section className="li-form-section" aria-label={tr("Lumen zur Nachricht")}><h3>{tr("Mit Lumen weiter")}</h3>
            <div className="inline-actions">{([["summary","Zusammenfassen"],["reply","Antwort vorbereiten"],["steps","Nächste Schritte"]] as const).map(([purpose,label])=><button key={purpose} disabled={busy||reading||!canCreate} onClick={()=>void act(async()=>{
              if(analysisIntent.current?.message!==selected.reference_id||analysisIntent.current?.purpose!==purpose)analysisIntent.current={message:selected.reference_id,purpose,operation_id:crypto.randomUUID()};
              await api("/inbox/messages/"+selected.reference_id+"/analyses",{operation_id:analysisIntent.current.operation_id,purpose});
              analysisIntent.current=null;setAnalysisRefresh(v=>v+1);
            })}>{tr(label)}</button>)}</div>
            <p className="muted">{tr("Lumen liest diese Nachricht. Ergebnisse sind Vorschläge; versendet wird erst nach deiner Freigabe.")}</p>
            {analysisError&&<p className="error" role="alert">{analysisError}</p>}
            {analyses.map((a,index)=><details open={index===0} className="li-analysis" key={a.id}><summary>{tr(a.purpose==="summary"?"Zusammenfassung":a.purpose==="reply"?"Antwortvorschlag":"Nächste Schritte")}</summary>{["queued","running"].includes(a.state)?<p role="status">{tr("Lumen bearbeitet die Mail …")}</p>:a.result?<><div className="inbox-body">{a.result}</div>{a.purpose==="reply"&&<button disabled={busy} onClick={()=>void act(async()=>{const values=await api("/inbox/messages/"+selected.reference_id+"/compose?mode=reply");onCompose({...values,body:a.result+"\n\n"+values.body,token:crypto.randomUUID()});})}>{tr("Als Antwortentwurf prüfen")}</button>}<div className="inline-actions"><button onClick={()=>setHandoff({target:"note",analysis:a.id})}>{tr("In Notes speichern")}</button><button onClick={()=>setHandoff({target:"project_task",analysis:a.id})}>{tr("Projektaufgabe erstellen")}</button><button onClick={()=>setHandoff({target:"conversation",analysis:a.id})}>{tr("Mit Lumen besprechen")}</button></div></>:<p className="error" role="status">{a.error||tr("Diese Analyse konnte nicht abgeschlossen werden.")}</p>}</details>)}
          </section>
          {showImages&&!selected.body_html&&!!selected.external_images?.length&&<div className="li-mail-images">{selected.external_images.map((img,index)=><img key={index} src={"/api/inbox/messages/"+selected.reference_id+"/images/"+index} alt={img.alt||tr("Externes Bild – möglicherweise nicht verfügbar")} loading="lazy" referrerPolicy="no-referrer"/>)}</div>}
</>}
        </> : <div className="li-empty"><MailOpen size={28}/><h3>{tr("Deine Post im Blick")}</h3><p>{tr("Wähle eine Nachricht. Antworten, Anhänge und nächste Schritte bleiben hier zusammen.")}</p></div>}
      </section>
    </div>
    {attachment&&selected&&<InboxAttachment message={selected.reference_id} part={attachment.id} name={attachment.name} close={()=>setAttachment(null)}/>}
    {handoff&&selected&&<InboxHandoff key={selected.reference_id+handoff.target+(handoff.analysis||"")} message={selected.reference_id} target={handoff.target} analysis={handoff.analysis} close={()=>setHandoff(null)}/>}
  </section>;
}
