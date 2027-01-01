import {Loading} from "./loading";
import { Suspense, useEffect, useRef, useState, type FocusEvent, type KeyboardEvent as MenuKey, type MouseEvent, type MutableRefObject } from "react";
import { Archive, ArrowLeft, Clock, Download, FolderInput, ListFilter, Mail, MailOpen, MailWarning, MoreHorizontal, RefreshCw, Reply, ReplyAll, Repeat2, Search, ShieldCheck, Star, Trash2, Forward, Tag, ChevronUp, ChevronDown, Keyboard, X, ExternalLink } from "lucide-react";
import { LumenHalo } from "./lumen-halo";
import { api } from "./api";
import { tr,locale } from "./i18n";
import { InChat } from "./chat-links";
import type { InboxAccount } from "./inbox-accounts";
import { MailComposer, type ComposeIntent, type MailDraft, type MailComposerHandle } from "./inbox-composer";
import type { InboxPreferencesValue } from "./inbox-preferences";
import { InboxHandoff, type InboxHandoffTarget } from "./inbox-handoff";
import { InboxAttachment } from "./inbox-attachment";
import { ContextTranslation } from "./context-translation";
import { InboxMailBody } from "./inbox-mail-body";
import { PhotoThumbnailCache } from "./photo-thumbnail-cache";
import type { InboxMessageCache } from "./inbox-cache";
import {inboxShortcut,adjacentMessage} from "./inbox-shortcuts";
import { InboxSync,folderState,type InboxSyncState } from "./inbox-sync";
import {saveOfflineMail} from "./inbox-offline-store";
import { useMailPurge } from "./inbox-mail-trash";
import { InboxThread } from "./inbox-thread";
import { InboxChat } from "./inbox-chat";
import { later } from "./ui";
const InboxAlways=later(()=>import("./inbox-always").then(m=>({default:m.InboxAlways})));

export type InboxMessage = {
  reference_id: string; reference_revision: number; account_id: string; folder: string; uid: number; validity: string;
  subject: string; sender: string; sent: string; to: string; cc?: string; body?: string; body_html?: string; truncated?: boolean; view_url?: string;
  labels?:string[];unread?: boolean; favorite: boolean; snoozed_until: string | null; followup_at: string | null; wait_for_reply: boolean;
  external_images?: {src:string;alt:string}[];
  attachments?: { id: number; name: string; size: number }[];
};
type Folder = { id: string; name: string; system?: boolean; fixed?: boolean };
// What the server knows to hang on a mail: things made from it, and rule runs it started.
type MailLink = { kind: "task"|"event"|"note"|"project"|"project_task"|"conversation"|"file"|"rule"; id: string; title?: string; url?: string; calendar?: string; state?: string; run?: string };
const linkNames = { task: "Aufgabe", event: "Termin", note: "Notiz", project: "Projekt", project_task: "Projektaufgabe", conversation: "Gespräch", file: "Datei", rule: "Regel" } as const;
type Receipt = { id: string; state: string; results: InboxMessage[]; detail: string };
const mailDate=(value:string,detail=false)=>{const date=new Date(value);return Number.isNaN(date.getTime())?value:date.toLocaleString(locale(),detail?{dateStyle:"medium",timeStyle:"short"}:{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});};
const boxNames: Record<string, string> = { inbox: "Posteingang", favorites: "Favoriten", later: "Später", waiting: "Warten auf Antwort", archive: "Archiv", trash: "Papierkorb", spam: "Spam", sent: "Gesendet" };

export function InboxMail({ userId,mailCache,images,account, box, embedded, canCreate, chatOpen, closeChat, toggleChat, onCompose, onDetail, onBusy, onMaterial, onRule, onAccounts, initialReference, onSelected, onDirty, intent, accounts, closeIntent, onSaved, controller }: {
  userId?:string;mailCache:InboxMessageCache;images:PhotoThumbnailCache;
  intent:ComposeIntent|null;accounts:InboxAccount[];closeIntent:()=>void;onSaved:(draft:MailDraft)=>void;controller:MutableRefObject<MailComposerHandle|null>;
  account: InboxAccount | undefined; box: string; embedded: boolean; canCreate: boolean;
  initialReference?: string | null; onSelected?:(id:string|null)=>void; onDirty:(value:boolean)=>void; chatOpen:boolean; closeChat:()=>void; toggleChat:()=>void;
  onCompose: (intent: ComposeIntent) => void; onDetail: (value: boolean) => void; onBusy: (value: boolean) => void;
  onMaterial: (kind: "task" | "event"|"rule", message: InboxMessage) => void;
  onRule: (rule: string) => void;
  onAccounts: () => void;
}) {
  // A Gmail mailbox over a service connection: Gmail keeps it, so nothing is synced or read ahead. Writing from it not yet.
  const remote=!!account?.service_id;
  // How many mails Google kept back in what is listed, at least.
  const [hidden,setHidden]=useState(0);
  const [shortcutsOpen,setShortcutsOpen]=useState(false);const shortcutsDialog=useRef<HTMLDialogElement>(null);
  useEffect(()=>{if(shortcutsOpen)shortcutsDialog.current?.showModal();},[shortcutsOpen]);
  const [labelRows,setLabelRows]=useState<{name:string;count:number}[]>([]),[activeLabel,setActiveLabel]=useState(''),[tagging,setTagging]=useState(false),[newLabel,setNewLabel]=useState(''),[searchName,setSearchName]=useState(''),[savingSearch,setSavingSearch]=useState(false);
  const [syncRevision,setSyncRevision]=useState(0),[manualSync,setManualSync]=useState(0),[accessDenied,setAccessDenied]=useState(false);
  const [rows, setRows] = useState<InboxMessage[]>([]), [folders, setFolders] = useState<Folder[]>([]);
  const [selected, setSelected] = useState<InboxMessage | null>(null), [marked, setMarked] = useState<Set<string>>(new Set());
  const [next, setNext] = useState<number | string | null>(null), [query, setQuery] = useState(""), [search, setSearch] = useState("");
  const [filters,setFilters]=useState({sender:'',recipient:'',after_date:'',before_date:'',status:'any',flagged:false,scope:'all'}),[filterKey,setFilterKey]=useState('');
  const [folder, setFolder] = useState("INBOX"), [target, setTarget] = useState(""), [chooser, setChooser] = useState(false);
  const [busy, setBusy] = useState(false), [reading, setReading] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  // Where the listed rows stand. "pending": the mailbox has not answered yet; "failed": it did not. In both they are
  // the stored state of `storedAt` and must not pass for the mailbox of now.
  const [mailbox,setMailbox]=useState<"pending"|"read"|"failed">("pending"),[storedAt,setStoredAt]=useState("");
  const answered=useRef(false);
  const [organizing, setOrganizing] = useState(false),[organizationRevision,setOrganizationRevision]=useState(0), [snooze, setSnooze] = useState(""), [followup, setFollowup] = useState(""), [waiting, setWaiting] = useState(false);
  const [preferences,setPreferences]=useState<InboxPreferencesValue|null>(null),[showImages,setShowImages]=useState(false);
  const [attachment,setAttachment]=useState<{id:number;name:string}|null>(null);
  const [handoff,setHandoff]=useState<{target:InboxHandoffTarget;analysis?:string}|null>(null),[always,setAlways]=useState(false),[links,setLinks]=useState<MailLink[]>([]);
  const [chatPane,setChatPane]=useState("Inhalt"),[chatDirty,setChatDirty]=useState(false),[composeDirty,setComposeDirty]=useState(false),[composeDraft,setComposeDraft]=useState<MailDraft|null>(null);
  const composing=!!intent&&intent.source_id===selected?.reference_id;
  const composingRef=useRef(composing);composingRef.current=composing;
  const locked=chatDirty||composeDirty;
  useEffect(()=>setComposeDraft(intent?.revision?intent as MailDraft:null),[intent?.token]);
  useEffect(()=>{if(chatOpen)setChatPane("Lumen");},[chatOpen]);
  useEffect(()=>{onDirty(locked);return()=>onDirty(false);},[locked,onDirty]);
  const folderAccount=useRef<string|null>(null);
  const initialHandled=useRef<string|null>(null);
  const generation = useRef(0), selection = useRef(0), pending = useRef(false);
  const organized = !!activeLabel||["favorites", "later", "waiting"].includes(box);
  const chosenFolder = box === "inbox" ? folder : box === "provider" ? folder : account?.preferences[(box + "_folder") as keyof InboxAccount["preferences"]] || "";
  useEffect(()=>{const c=new AbortController();void api<InboxPreferencesValue>("/inbox/preferences",undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setPreferences(v);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[]);
  useEffect(()=>{if(!account){setLabelRows([]);return;}const c=new AbortController();void api<{items:typeof labelRows}>('/inbox/labels?account='+account.id,undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted)setLabelRows(value.items);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[account?.id]);
  useEffect(()=>{setActiveLabel('');setTagging(false);},[account?.id,box]);
  useEffect(()=>setShowImages(!!preferences?.load_images),[selected?.reference_id,preferences?.load_images]);
  useEffect(() => { onDetail(!!selected); return () => onDetail(false); }, [selected, onDetail]);
  const linkedMail=selected?.reference_id;
  // What Lumen found about the sender, by the signature of the original. Asked after the mail is on screen.
  const [sender,setSender]=useState<{id?:string;sender?:string|null;provider?:boolean}>({});
  const ownCopy=box==='sent'||box==='drafts'||!!selected&&selected.folder===account?.preferences.sent_folder;
  useEffect(()=>{if(!linkedMail||ownCopy)return;const c=new AbortController();void api<typeof sender>("/inbox/messages/"+linkedMail+"/sender",undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted)setSender({...value,id:linkedMail});}).catch(()=>{/* Nothing to say; the mail reads without it. */});return()=>c.abort();},[linkedMail,ownCopy]);
  useEffect(()=>{setLinks([]);if(!linkedMail||handoff)return;const c=new AbortController();void api<{items:MailLink[]}>("/inbox/messages/"+linkedMail+"/links",undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted)setLinks(value.items);}).catch(()=>{/* Links are an extra; the mail reads without them. */});return()=>c.abort();},[linkedMail,!!handoff]);
  useEffect(() => { onBusy(busy); return () => onBusy(false); }, [busy, onBusy]);
  async function load(cursor?: number | string, signal?: AbortSignal) {
    if (!account) { setRows([]); setNext(null); setMailbox("read"); return []; }
    const token = ++generation.current;
    const wanted=()=>!signal?.aborted && token === generation.current;
    if(!cursor){setMailbox("pending");setNext(null);}
    let items: InboxMessage[], more: typeof next;
    try {
    if (organized) {
      const page = await api("/inbox/organized?view=" + (activeLabel?"label&label="+encodeURIComponent(activeLabel):box) + (cursor ? "&after=" + cursor : ""), undefined, undefined, signal);
      items = page.items.filter((m: InboxMessage) => m.account_id === account.id); more = page.next;
      if(wanted())setHidden(0);
    } else if(search||filterKey){
      const options=filterKey?JSON.parse(filterKey):{};
      const page=await mailCache.provider(()=>api('/inbox/accounts/'+account.id+'/search?'+new URLSearchParams({...options,query:search,...(cursor?{cursor:String(cursor)}:{})}),undefined,undefined,signal));
      items=page.messages;more=page.next;setFolders(page.folders);if(wanted())setHidden(old=>(cursor?old:0)+(page.hidden||0));folderAccount.current=account.id;
      if(page.truncated)setNotice(tr('Die Suche umfasst die ersten 200 Ordner.'));
    } else {
      if (!chosenFolder) { setRows([]); setNext(null); setMailbox("read"); return []; }
      const page=await mailCache.provider(()=>api("/inbox/accounts/" + account.id + "/messages?folder=" + encodeURIComponent(String(chosenFolder)) +
        (cursor ? "&before=" + cursor : remote ? "" : "&ahead=5") + (search ? "&search=" + encodeURIComponent(search) : "")+(folderAccount.current!==account.id?"&include_folders=true":""), undefined, undefined, signal));
      if(page.folders){setFolders(page.folders);folderAccount.current=account.id;if(page.truncated)setNotice(tr("Die Ordnerliste wurde begrenzt. Weitere Ordner im Mailprogramm verwalten."));}
      items = page.messages; more = page.before;
      if(wanted())setHidden(old=>(cursor?old:0)+(page.hidden||0));
      // The first five mails come with the list from the same mailbox session and open at once.
      for(const message of (page.ahead||[]) as InboxMessage[])if(!mailCache.has(message.reference_id))mailCache.put(message);
    }
    } catch (e) { if(!cursor&&wanted())setMailbox("failed"); throw e; }
    if (!wanted()) return [];
    setAccessDenied(false);
    if(!cursor){answered.current=true;setMailbox("read");setStoredAt(new Date().toISOString());}
    setRows(old => cursor ? [...old, ...items.filter(m => !old.some(o => o.reference_id === m.reference_id))] : items.map(m=>({...old.find(o=>o.reference_id===m.reference_id),...m}))); setNext(more);return items;
  }
  function failed(error:unknown){const e=error as Error&{status?:number};if(e.name==='AbortError')return;if([401,403,404].includes(e.status||0)){mailCache.clear();images.clear();setRows([]);setAccessDenied(true);setSelected(old=>composingRef.current&&old?{...old,body:undefined,body_html:undefined,attachments:[],external_images:[]}:null);}setError(e.message+(composingRef.current?" "+tr("Dein Text bleibt in diesem Fenster erhalten."):""));}
  async function act(fn: () => Promise<unknown>) {
    if (pending.current) return; pending.current = true; setBusy(true); setError(""); setNotice("");
    try { await fn(); } catch (e) { failed(e); } finally { pending.current = false; setBusy(false); }
  }
  useEffect(() => {
    const c = new AbortController(); ++selection.current; setSelected(null); setMarked(new Set()); setRows([]); setNext(null); setError(""); setNotice("");
    setStoredAt(""); answered.current=false;
    // What Lumen already keeps of this folder shows at once; the mailbox read below replaces it.
    if(account&&!remote&&chosenFolder&&!organized&&!search&&!filterKey)void folderState(account.id,String(chosenFolder),[],c.signal).then(value=>{
      if(c.signal.aborted||answered.current||value.stale||!value.messages?.length)return;
      setStoredAt(value.checked_at||"");setRows(old=>old.length?old:value.messages!);
    }).catch(()=>{/* The mailbox read and the sync line say what is wrong. */});
    void load(undefined,c.signal).then(()=>{if(!c.signal.aborted&&initialReference&&account&&initialHandled.current!==initialReference){initialHandled.current=initialReference;void open({reference_id:initialReference} as InboxMessage);}}).catch(e => { if (!c.signal.aborted) failed(e); });
    return () => { c.abort(); generation.current++; selection.current++; };
  }, [account?.id, box, chosenFolder, search,filterKey,activeLabel]);
  useEffect(()=>{if(initialReference&&account&&initialHandled.current!==initialReference){initialHandled.current=initialReference;void open({reference_id:initialReference} as InboxMessage);}},[initialReference,account?.id]);
  function update(items: InboxMessage[]) {
    for(const item of items){const old=mailCache.read(item.reference_id);if(old)mailCache.put({...old,...item});else mailCache.put(item);}
    setRows(old => old.map(r => items.find(m => m.reference_id === r.reference_id) || r));
    setSelected(old => old ? { ...old, ...items.find(m => m.reference_id === old.reference_id) } : null);
  }
  async function change(action: string, items = rows.filter(m => marked.has(m.reference_id)), destination?: string) {
    const preference=account?.preferences,archive=action==='move'&&destination===preference?.archive_folder;
    // A Gmail label also lists mail that is archived already: there is nothing left to do with it.
    if(remote&&archive)items=items.filter(m=>m.folder!==destination);
    const removing=new Set(items.map(row=>row.reference_id)),index=visible.findIndex(row=>row.reference_id===selected?.reference_id);
    const successor=action==='move'&&preferences?.auto_next&&selected&&removing.has(selected.reference_id)?visible.slice(index+1).find(row=>!removing.has(row.reference_id))||visible.slice(0,index).reverse().find(row=>!removing.has(row.reference_id)):null;
    // Gmail lists a mail under each of its labels: a move takes it out of the listed one, archiving keeps it there.
    const listed=remote&&action==='move'&&!search&&!filterKey&&!organized?String(chosenFolder):undefined;
    const view=folders.find(f=>f.id===listed),source=archive?undefined:listed;
    // Starred and sent mail stays listed there, and archived mail stays under its label.
    const kept=!!view&&destination!==preference?.trash_folder&&destination!==preference?.spam_folder&&(!!view.fixed||!view.system&&destination===preference?.archive_folder);
    // Google takes one mail per call and asks before each one that goes to the trash.
    const size=!remote?200:destination&&destination===preference?.trash_folder?1:10;
    for (let i = 0; i < items.length; i += size) {
      const result = await mailCache.provider(()=>api<Receipt>("/inbox/messages/actions", { operation_id: crypto.randomUUID(), action,
        messages: items.slice(i, i + size).map(m => ({ id: m.reference_id, revision: m.reference_revision })), ...(destination ? { destination } : {}), ...(source ? { source } : {}) }));
      update(result.results);
      if (result.state !== "accepted") throw Error(result.detail || tr("Ausführung unklar. Postfach neu laden. Die Aktion wird nicht automatisch wiederholt."));
      if (action === "move" && !kept) {
        const moved = new Set(result.results.map(m => m.reference_id));
        setRows(old => old.filter(m => !moved.has(m.reference_id))); setSelected(old => old && moved.has(old.reference_id) ? null : old);
      }
    }
    if(successor)await open(successor);
    setMarked(new Set()); setChooser(false); setNotice(tr("Auswahl aktualisiert."));
  }
  async function open(item: InboxMessage) {
    initialHandled.current=item.reference_id;
    const token = ++selection.current; setSelected(item.sender!==undefined?item:null); setChatPane("Inhalt");setTagging(false); setReading(true); setOrganizing(false); setHandoff(null); setAlways(false); setError("");
    try {
      const known=rows.find(row=>row.reference_id===item.reference_id)||item;
      const cached=mailCache.read(item.reference_id);
      // A mail read before or ahead shows at once; its stored state (labels, reminders) follows from the server.
      if(cached){setSelected({...cached,...known});setReading(false);}
      let message = cached?{...cached,...known,...await api<InboxMessage>("/inbox/messages/"+item.reference_id+"/reference")}:await mailCache.provider(async()=>mailCache.read(item.reference_id)||api<InboxMessage>("/inbox/messages/" + item.reference_id));
      mailCache.put(message);
      if (token !== selection.current) return;
      setSelected(message); setReading(false); update([message]);void saveOfflineMail(userId,message).catch(()=>setNotice(tr("Offlinekopie konnte nicht gespeichert werden. Die Servermail bleibt erhalten.")));onSelected?.(message.reference_id);
      if (message.unread) {
        // Marking as read is one more mailbox round trip; the mail is already on screen while it runs.
        const result = await mailCache.provider(()=>api<Receipt>("/inbox/messages/actions", { operation_id: crypto.randomUUID(), action: "read", messages: [{ id: message.reference_id, revision: message.reference_revision }] }));
        if (token === selection.current && result.state === "accepted") update(result.results);
      }
    } catch (e) { if(token===selection.current){const status=(e as {status:number}).status;
      if(status===409){mailCache.clear();images.clear();setSelected(null);setError((e as Error).message);}
      // A listed mail that is gone from the mailbox takes only itself with it; if the whole account is, the list read says so.
      else if(status===404){mailCache.remove(item.reference_id);setSelected(null);onSelected?.(null);setError((e as Error).message);setRows(old=>old.filter(row=>row.reference_id!==item.reference_id));void load().catch(failed);}
      else failed(e);} }
    finally { if (token === selection.current) setReading(false); }
  }
  // Read ahead: connecting to the mailbox costs about a second per read, so the mails most likely to be opened
  // next (from the open one downwards, else the top of the list) are read five per mailbox session, in the
  // background and after anything the user asked for. Opening one of them then needs no mailbox at all.
  // The first five of a freshly listed folder already came with the list; this continues below them and
  // reads a newly arrived mail. At Google every mail is a call of its own and counts against a daily quota: only the
  // next five are read there, one at a time, so that a click never waits for more than one.
  const asked=useRef(new Set<string>()),[aheadRound,setAheadRound]=useState(0);
  useEffect(()=>{asked.current=new Set();},[mailCache]);
  useEffect(()=>{
    if(reading||locked||busy||accessDenied||mailbox!=="read"||!rows.length)return;
    const start=Math.max(0,rows.findIndex(row=>row.reference_id===selected?.reference_id));
    const near=[...rows.slice(start),...rows.slice(0,start).reverse()].slice(0,remote?5:25).filter(row=>!mailCache.has(row.reference_id)&&!asked.current.has(row.reference_id));
    const batch=near.filter(row=>row.folder===near[0].folder&&row.validity===near[0].validity).slice(0,remote?1:5);
    if(!batch.length)return;
    let cancelled=false;
    const timer=setTimeout(()=>{void mailCache.provider(async()=>{
      if(cancelled)return null;
      for(const row of batch)asked.current.add(row.reference_id);
      return api<{messages:InboxMessage[]}>("/inbox/messages/ahead?ids="+batch.map(row=>row.reference_id).join(","));
    },true).then(value=>{if(!value)return;for(const message of value.messages)if(!mailCache.has(message.reference_id))mailCache.put(message);setAheadRound(round=>round+1);}).catch(e=>{if([401,403].includes(e.status)){mailCache.clear();images.clear();}});},200);
    return()=>{cancelled=true;clearTimeout(timer);};
  },[selected?.reference_id,reading,locked,busy,accessDenied,mailbox,rows,mailCache,aheadRound]);
  const visible = rows.filter(m => (box !== "inbox" || !m.snoozed_until || new Date(m.snoozed_until) <= new Date()) &&
    (!organized || !query || (m.subject + " " + m.sender).toLocaleLowerCase().includes(query.toLocaleLowerCase())));
  const messageIndex=visible.findIndex(row=>row.reference_id===selected?.reference_id);
  async function navigate(direction:number){if(!selected||locked||reading)return;const adjacent=adjacentMessage(visible,selected.reference_id,direction);if(adjacent){await open(adjacent);return;}if(direction>0&&next!==null){const incoming=await load(next);if(incoming.length)await open(incoming[0]);}}
  async function reply(mode:'reply'|'reply_all'|'forward'){if(!selected||!canCreate)return;const values=await mailCache.provider(()=>api('/inbox/messages/'+selected.reference_id+'/compose?mode='+mode));onCompose({...values,mode,token:crypto.randomUUID()});}
  function back(){selection.current++;setSelected(null);onSelected?.(null);}
  async function readPreference(key:'shortcuts'|'auto_next',value:boolean){const current=await api<InboxPreferencesValue>('/inbox/preferences');setPreferences(await api<InboxPreferencesValue>('/inbox/preferences',{...current,[key]:value},'PUT'));}
  useEffect(()=>{function key(event:KeyboardEvent){const writing=event.target instanceof Element&&!!event.target.closest('input,textarea,select,[contenteditable],[role=textbox],[role=combobox]');const action=inboxShortcut(event,writing||!!document.querySelector('dialog[open],.li-message-actions details[open]'));if(!action)return;
    if(action==='help'){event.preventDefault();setShortcutsOpen(true);return;}if(!preferences?.shortcuts||busy||locked||reading||composing||accessDenied)return;
    if(action==='search'){event.preventDefault();document.querySelector<HTMLInputElement>('.li-mail-search input[type=search]')?.focus();return;}
    if(!selected)return;event.preventDefault();
    if(action==='next'||action==='previous')void act(()=>navigate(action==='next'?1:-1));else if(action==='back')back();else if(action==='reply'||action==='reply_all'||action==='forward')void act(()=>reply(action));
    else if(canCreate&&action==='star')void act(()=>change(selected.favorite?'unstar':'star',[selected]));
    else if(canCreate&&(action==='archive'||action==='trash')){const folder=account?.preferences[action==='archive'?'archive_folder':'trash_folder'];if(folder)void act(()=>change('move',[selected],String(folder)));else setNotice(tr('Ordner unter Konten zuordnen.'));}
  }window.addEventListener('keydown',key);return()=>window.removeEventListener('keydown',key);},[preferences?.shortcuts,busy,locked,reading,composing,accessDenied,selected,visible,next,canCreate,account]);
  const allMarked = !!visible.length && visible.every(m => marked.has(m.reference_id));
  function startOrganizing() {
    if (!selected) return;
    const local = (v: string | null) => v ? new Date(new Date(v).getTime() - new Date(v).getTimezoneOffset() * 60000).toISOString().slice(0, 16) : "";
    setSnooze(local(selected.snoozed_until)); setFollowup(local(selected.followup_at)); setWaiting(selected.wait_for_reply);setOrganizationRevision(selected.reference_revision); setOrganizing(true);
  }
  function synced(value:InboxSyncState){
    if(accessDenied){setAccessDenied(false);setError('');if(selected)void open(selected);}
    setSyncRevision(v=>v+1);
    if(organized||search||filterKey||value.stale)return;
    if(value.validity&&rows[0]&&value.validity!==rows[0].validity){
      mailCache.clear();images.clear();if(!composing){setSelected(null);onSelected?.(null);}setNotice(tr('Der Mailordner wurde erneuert. Dein Entwurf bleibt erhalten.'));void load().catch(failed);return;
    }
    const gone=new Set(value.gone||[]),fresh=value.messages||[];
    for(const id of gone){mailCache.read(id)?.external_images?.forEach((_,index)=>images.remove('/api/inbox/messages/'+id+'/images/'+index));mailCache.remove(id);}
    setSelected(old=>old?{...old,...fresh.find(item=>item.reference_id===old.reference_id)}:null);
    setRows(old=>{const merged=new Map(old.filter(item=>!gone.has(item.reference_id)).map(item=>[item.reference_id,item]));for(const item of fresh)merged.set(item.reference_id,{...merged.get(item.reference_id),...item});return [...merged.values()].sort((a,b)=>b.uid-a.uid);});
    if(selected&&gone.has(selected.reference_id)){if(!composing){setSelected(null);onSelected?.(null);}else setNotice(tr('Die Originalmail ist nicht mehr verfügbar. Dein Entwurf bleibt erhalten.'));}
  }
  async function labelMessage(names:string[]){if(!selected)return;const value=await api<InboxMessage>('/inbox/messages/'+selected.reference_id,{revision:selected.reference_revision,labels:names},'PATCH');update([value]);setNewLabel('');setLabelRows((await api<{items:typeof labelRows}>('/inbox/labels?account='+selected.account_id)).items);if(activeLabel)setRows(old=>old.filter(row=>row.labels?.includes(activeLabel)));}
  function applySaved(index:number){const saved=preferences?.saved_searches?.[index];if(!saved)return;const values=Object.fromEntries(Object.entries(saved.filters).filter(([key,value])=>value!==null&&key!=='cursor'&&key!=='query'&&value!==''));setFilters({sender:'',recipient:'',after_date:'',before_date:'',status:'any',flagged:false,...values,scope:values.folder?'folder':'all'} as typeof filters);setQuery(String(saved.filters.query||''));setSearch(String(saved.filters.query||''));setFilterKey(JSON.stringify(values));setActiveLabel('');}
  async function saveSearch(){if(!account||!searchName.trim())return;const prefs=await api<InboxPreferencesValue>('/inbox/preferences');const saved=await api<InboxPreferencesValue>('/inbox/preferences',{...prefs,saved_searches:[...(prefs.saved_searches||[]),{name:searchName.trim(),account_id:account.id,filters:{...(filterKey?JSON.parse(filterKey):{}),query:search}}]},'PUT');setPreferences(saved);setSearchName('');setSavingSearch(false);setNotice(tr('Suche gespeichert.'));}
  const selectedItems = rows.filter(m => marked.has(m.reference_id));
  // The provider's trash folder can be emptied for good; Gmail does not give Lumen that.
  const bin = box==="trash" && !search && !filterKey && !activeLabel && !!account?.preferences.trash_folder && String(chosenFolder)===account.preferences.trash_folder;
  const purge = useMailPurge(account, userId, (gone, refused) => {
    const removed = new Set(gone);
    gone.forEach(id => mailCache.remove(id));
    setRows(old => old.filter(m => !removed.has(m.reference_id))); setSelected(old => old && removed.has(old.reference_id) ? null : old); setMarked(new Set());
    void load().then(()=>{ if(refused) setError(refused); }).catch(failed);
  });
  const forGood = (ids?:string[]) => void act(() => purge.ask(ids));
  const stand=tr("Gespeicherter Stand")+(storedAt?" ("+mailDate(storedAt)+")":"")+".";
  function spamButton(items: InboxMessage[]) {
    const spam = account?.preferences.spam_folder;
    const restore = !!spam && items.every(item => item.folder === spam);
    const label = !spam ? "Spam einrichten" : restore ? "Kein Spam" : "Spam";
    const Icon = restore ? ShieldCheck : MailWarning;
    return <button disabled={busy||reading||locked||!canCreate} title={tr(!spam ? "Spamordner unter Konten zuordnen" : restore ? "In den Posteingang verschieben" : "In Spam verschieben")} onClick={() => {
      if (!spam) { onAccounts(); return; }
      const destination = restore ? "INBOX" : spam;
      void act(() => change("move", items.filter(item => item.folder !== destination), destination));
    }}><Icon size={16}/>{tr(label)}</button>;
  }
  // Menus are plain <details>: they close on Escape, when focus leaves, and after a choice.
  const menu={onBlur:(e:FocusEvent<HTMLDetailsElement>)=>{if(!e.currentTarget.contains(e.relatedTarget))e.currentTarget.open=false;},onKeyDown:(e:MenuKey<HTMLDetailsElement>)=>{if(e.key==="Escape"){e.preventDefault();e.currentTarget.open=false;e.currentTarget.querySelector("summary")?.focus();}}};
  const chosen=(e:MouseEvent<HTMLDivElement>)=>{if((e.target as HTMLElement).closest("button"))(e.currentTarget.parentElement as HTMLDetailsElement).open=false;};
  function folderName(id:string){const f=folders.find(f=>f.id===id);return f?f.system?tr(f.name):f.name:id;}
  const person=(value:string)=>value.replace(/\s*<[^>]+>\s*$/, "") || value;
  const initial=(value:string)=>person(value).trim().charAt(0).toUpperCase();
  function moveSelected(kind:"archive"|"trash"){const destination=account?.preferences[kind==="archive"?"archive_folder":"trash_folder"];if(destination&&selected)void act(()=>change("move",[selected],String(destination)));else setNotice(tr("Ordner unter Konten zuordnen."));}
  return <section aria-label={tr("Post")} className="li-mail">
    {shortcutsOpen&&<dialog ref={shortcutsDialog} className="li-shortcuts" aria-labelledby="inbox-shortcuts-title" onCancel={e=>{e.preventDefault();setShortcutsOpen(false);}}><header><h2 id="inbox-shortcuts-title">{tr('Tastenkürzel')}</h2><button aria-label={tr('Schließen')} onClick={()=>setShortcutsOpen(false)}><X size={18}/></button></header><p>{tr('Mailaktionen bleiben beim Schreiben und in Dialogen aus. Gedrückthalten wiederholt keine Aktion.')}</p><fieldset disabled={busy}><label className="check"><input type="checkbox" checked={!!preferences?.shortcuts} onChange={e=>void act(()=>readPreference('shortcuts',e.target.checked))}/>{tr('Tastenkürzel verwenden')}</label><label className="check"><input type="checkbox" checked={!!preferences?.auto_next} onChange={e=>void act(()=>readPreference('auto_next',e.target.checked))}/>{tr('Nach Archivieren oder Papierkorb weiterblättern')}</label></fieldset><dl>{[['J / K','Nächste / vorherige Nachricht'],['R / A / F','Antworten / allen antworten / weiterleiten'],['E','Archiv'],['Entf','Papierkorb'],['S','Favorit'],['/','Suchen'],['Esc','Zur Nachrichtenliste'],['?','Tastenkürzel']].map(([key,label])=><div key={key}><dt><kbd>{tr(key)}</kbd></dt><dd>{tr(label)}</dd></div>)}</dl></dialog>}
    {error && <p role="alert" className="error">{tr(error)}</p>}{notice && <p role="status" className="li-notice">{notice}</p>}
    {!account && <p className="li-empty">{tr("Füge unter Konten dein Mailkonto hinzu.")}</p>}
    {account && !organized && !chosenFolder && <p className="li-notice">{tr("Diesem Bereich ist noch kein Mailordner zugeordnet. Wähle ihn unter Konten → Ordnerzuordnung.")}</p>}
    <div className="inbox-columns li-mail-columns" data-reading={!!selected} data-pane={chatOpen?chatPane:"Inhalt"} data-chat-open={chatOpen}>
      {selected&&chatOpen&&<div className="li-chat-pane-switch" aria-label={tr("Inhaltsansicht")}><button aria-pressed={chatPane==="Inhalt"} onClick={()=>setChatPane("Inhalt")}>{tr("Inhalt")}</button><button aria-pressed={chatPane==="Lumen"} onClick={()=>setChatPane("Lumen")}>Lumen</button></div>}
      <section className="panel inbox-list" aria-label={tr("Nachrichtenliste")}>
        {/* Everything that works on the list lives with the list, so an open mail has nothing above it. */}
        <div className="li-mail-search"><form onSubmit={e => { e.preventDefault(); if(locked||busy||!account)return; setActiveLabel('');setSearch(query.trim());const {scope,...fields}=filters;const active=Object.fromEntries(Object.entries(fields).filter(([k,v])=>v&&!(k==='status'&&v==='any')));setFilterKey(query.trim()||Object.keys(active).length?JSON.stringify({...active,...(scope==='folder'?{folder:String(chosenFolder)}:{})}):''); }}><label className="li-search"><Search size={17}/><input type="search" disabled={locked||!account} aria-label={tr("Post durchsuchen")} placeholder={tr(organized ? "In dieser Liste suchen" : "In allen Mailordnern suchen")} maxLength={300} value={query} onChange={e => setQuery(e.target.value)}/></label>{!organized && <>{(search||filterKey)&&<button type="button" className="li-icon" aria-label={tr('Suche beenden')} title={tr('Suche beenden')} disabled={locked||busy} onClick={()=>{setQuery('');setSearch('');setFilterKey('');}}><X size={16}/></button>}<details className="li-search-filters" {...menu}><summary aria-label={tr('Filter')} title={tr('Filter')}><ListFilter size={17}/></summary><div className="li-filter-fields">
      <label>{tr('Suchbereich')}<select value={filters.scope} onChange={e=>setFilters({...filters,scope:e.target.value})}><option value="all">{tr('Alle Mailordner')}</option><option value="folder">{tr('Aktueller Mailordner')}</option></select></label>
      {(['sender','recipient'] as const).map(key=><label key={key}>{tr(key==='sender'?'Von':'An')}<input value={filters[key]} maxLength={254} onChange={e=>setFilters({...filters,[key]:e.target.value})}/></label>)}
      {(['after_date','before_date'] as const).map(key=><label key={key}>{tr(key==='after_date'?'Ab Datum':'Vor Datum')}<input type="date" value={filters[key]} onChange={e=>setFilters({...filters,[key]:e.target.value})}/></label>)}
      <label>{tr('Lesestatus')}<select value={filters.status} onChange={e=>setFilters({...filters,status:e.target.value})}><option value="any">{tr('Alle')}</option><option value="unread">{tr('Ungelesen')}</option><option value="read">{tr('Gelesen')}</option></select></label><label className="check"><input type="checkbox" checked={filters.flagged} onChange={e=>setFilters({...filters,flagged:e.target.checked})}/>{tr('Nur markierte')}</label>
      <button className="primary" disabled={busy||locked}>{tr("Suchen")}</button></div></details></>}</form></div>
        <div className="li-list-head"><h2>{activeLabel||tr(boxNames[box] || "Mailordner")}</h2>{account&&!remote&&<InboxSync live={mailbox==="read"} generation={manualSync} account={account.id} folder={String(chosenFolder||folder)} visible={rows.map(item=>item.reference_id)} canCreate={canCreate} apply={synced} failed={failed}/>}
          <details className="li-list-more" {...menu}><summary aria-label={tr("Mehr zur Liste")} title={tr("Mehr zur Liste")}><MoreHorizontal size={17}/></summary><div className="li-message-menu" onClick={chosen}>
            <button disabled={busy || mailbox==="pending" || !account} onClick={() => void act(async()=>{await load();if(canCreate&&!remote){await api("/inbox/accounts/"+account!.id+"/sync",{});setManualSync(v=>v+1);}})}><RefreshCw size={16}/>{tr("Aktualisieren")}</button>
            <button onClick={()=>setShortcutsOpen(true)}><Keyboard size={16}/>{tr("Tastenkürzel")}</button>
            {(search||filterKey)&&<button disabled={busy||locked} onClick={()=>setSavingSearch(v=>!v)}><Search size={16}/>{tr('Suche speichern')}</button>}
            {!(search||filterKey||activeLabel)&&<label>{tr("Mailordner")}<select value={folder} disabled={busy||locked} onChange={e => setFolder(e.target.value)}>{!folders.length && <option value="INBOX">{tr("Posteingang")}</option>}{folders.map(f => <option key={f.id} value={f.id}>{f.system?tr(f.name):f.name}</option>)}</select></label>}
            {account&&!!labelRows.length&&<label>{tr('Label')}<select disabled={busy||locked} value={activeLabel} onChange={e=>{setActiveLabel(e.target.value);setSearch('');setFilterKey('');setQuery('');}}><option value="">{tr('Alle Labels')}</option>{labelRows.map(label=><option value={label.name} key={label.name}>{label.name} · {label.count}</option>)}</select></label>}
            {account&&!!preferences?.saved_searches?.some(row=>row.account_id===account.id)&&<label>{tr('Gespeicherte Suche')}<select disabled={busy||locked} value="" onChange={e=>applySaved(Number(e.target.value))}><option value="" disabled>{tr('Auswählen')}</option>{preferences.saved_searches.map((saved,index)=>saved.account_id===account.id?<option value={index} key={index}>{saved.name}</option>:null)}</select></label>}
          </div></details></div>
        {savingSearch&&<form className="li-save-search" onSubmit={e=>{e.preventDefault();void act(saveSearch);}}><label>{tr('Name der Suche')}<input required autoFocus maxLength={100} disabled={busy||locked} value={searchName} onChange={e=>setSearchName(e.target.value)}/></label><button disabled={busy||locked||!searchName.trim()}>{tr('Speichern')}</button><button type="button" onClick={()=>setSavingSearch(false)}>{tr('Abbrechen')}</button></form>}
        {!!marked.size && <div className="li-selection"><label className="check"><input type="checkbox" checked={allMarked} disabled={busy||locked} onChange={e => setMarked(e.target.checked ? new Set(visible.map(m => m.reference_id)) : new Set())}/>{tr("Alle geladenen auswählen")}</label>
          <span>{marked.size} {tr("ausgewählt")}</span><button className="li-icon" aria-label={tr("Auswahl aufheben")} title={tr("Auswahl aufheben")} disabled={busy||locked} onClick={()=>{setMarked(new Set());setChooser(false);}}><X size={16}/></button>
          <div><button disabled={busy||locked} onClick={() => void act(() => change("read"))}><MailOpen size={16}/>{tr("Gelesen")}</button><button disabled={busy||locked} onClick={() => void act(() => change("unread"))}><Mail size={16}/>{tr("Ungelesen")}</button><button disabled={busy||locked} onClick={() => setChooser(!chooser)}><FolderInput size={16}/>{tr("Verschieben")}</button>
          <button disabled={busy || !account?.preferences.archive_folder} onClick={() => void act(() => change("move", selectedItems, account?.preferences.archive_folder || undefined))}><Archive size={16}/>{tr("Archiv")}</button>
          {spamButton(selectedItems)}
          {bin&&!remote ? <button disabled={busy||locked||!canCreate||purge.running||marked.size>200} onClick={() => forGood([...marked])}><Trash2 size={16}/>{tr("Endgültig löschen")}</button>
          : <button disabled={busy || !account?.preferences.trash_folder} onClick={() => void act(() => change("move", selectedItems, account?.preferences.trash_folder || undefined))}><Trash2 size={16}/>{tr("Papierkorb")}</button>}</div>
        </div>}
        {chooser && !!marked.size && <div className="li-notice"><label>{tr("Zielordner")}<select value={target} onChange={e => setTarget(e.target.value)}><option value="">{tr("Ordner wählen")}</option>{folders.filter(f => !f.fixed).map(f => <option value={f.id} key={f.id}>{f.system?tr(f.name):f.name}</option>)}</select></label><button disabled={busy || !target || !marked.size} onClick={() => void act(() => change("move", selectedItems, target))}>{tr("Auswahl verschieben")}</button></div>}
        {bin&&(remote ? <p className="muted li-readonly">{tr("Gmail erlaubt Lumen kein endgültiges Löschen. Leere den Papierkorb in Gmail.")}</p>
          : <div className="li-empty-trash"><button disabled={busy||locked||!canCreate||purge.running} onClick={() => forGood()}><Trash2 size={16}/>{tr("Papierkorb leeren")}</button></div>)}
        {purge.status&&<p role="status" className="li-notice">{purge.status}</p>}{purge.dialog}
        {remote&&<p className="muted li-readonly">{tr("Die Ordner sind deine Gmail-Labels. Neue anlegen und löschen kannst du in Gmail.")}{box==="spam"&&" "+tr("Den Spam-Ordner gibt Google dabei nicht heraus.")}</p>}
        {remote&&hidden>0&&<p className="muted li-readonly" role="status">{tr("Mindestens")} {hidden} {tr("ausgeblendet. Google gibt sie nicht heraus; in Gmail siehst du sie.")}</p>}
        {(busy||mailbox==="pending") && (!rows.length ? <Loading label={tr("Postfach wird aktualisiert …")}/> : <p role="status">{mailbox==="pending"&&stand+" "}{tr("Postfach wird aktualisiert …")}</p>)}
        {mailbox==="failed" && <div className="li-notice" role="status"><p>{tr("Postfach nicht aktualisiert.")}{!!rows.length&&" "+stand+" "+tr("Neue Nachrichten können fehlen.")}</p><button disabled={busy||locked} onClick={()=>{setError("");void load().catch(failed);}}><RefreshCw size={16}/>{tr("Erneut versuchen")}</button></div>}
        {visible.map(m => <div className={"li-message-row" + (m.reference_id === selected?.reference_id ? " active" : "") + (m.unread ? " unread" : "")} key={m.reference_id}>
          <label className="li-pick"><span className="li-avatar" aria-hidden="true">{initial(m.sender)}</span><input type="checkbox" aria-label={tr("Auswählen") + ": " + m.subject} checked={marked.has(m.reference_id)} disabled={busy||locked||mailbox==="pending"} onChange={e => setMarked(old => { const result = new Set(old); e.target.checked ? result.add(m.reference_id) : result.delete(m.reference_id); return result; })}/></label>
          <button className="li-message-open" aria-pressed={selected?.reference_id === m.reference_id} disabled={busy||locked} onClick={() => void open(m)}><span title={m.sender}>{person(m.sender)}</span><strong title={m.subject} className={m.unread ? "unread" : ""}>{m.subject || tr("Ohne Betreff")}</strong><small>{mailDate(m.sent)}{(search||filterKey)?' · '+folderName(m.folder):''}</small></button>
          <button className="li-icon" aria-label={tr(m.favorite ? "Favorit aufheben" : "Als Favorit markieren")} aria-pressed={m.favorite} disabled={busy||locked||mailbox==="pending"} onClick={() => void act(() => change(m.favorite ? "unstar" : "star", [m]))}><Star size={15} fill={m.favorite ? "currentColor" : "none"}/></button>
        </div>)}
        {!busy && mailbox==="read" && !visible.length && account && <p className="li-empty">{tr(search ? "Keine passenden Nachrichten." : "Hier sind keine Nachrichten.")}</p>}
        {next !== null && <button disabled={busy||locked} onClick={() => void act(() => load(next))}>{tr("Mehr laden")}</button>}
      </section>
      <fieldset disabled={chatDirty||accessDenied} className="panel inbox-reading" aria-label={tr("Nachricht")}>
        {selected ? <div className="li-read-col"><button className="li-mobile-back" disabled={busy||locked} onClick={back}><ArrowLeft size={16}/>{tr("Nachrichten")}</button>
          <div className="li-message-nav"><button disabled={busy||reading||locked||messageIndex===0||!visible.length} aria-label={tr('Vorherige Nachricht')} onClick={()=>void act(()=>navigate(-1))}><ChevronUp size={17}/></button><span>{messageIndex>=0?`${messageIndex+1} / ${visible.length}`:tr('Verknüpfte Nachricht')}</span><button disabled={busy||reading||locked||(messageIndex===visible.length-1&&next===null)} aria-label={tr('Nächste Nachricht')} onClick={()=>void act(()=>navigate(1))}><ChevronDown size={17}/></button></div>
          <h2>{selected.subject || tr("Ohne Betreff")}</h2><InboxThread key={account?.id} folderName={folderName} anchor={selected} blocked={accessDenied} generation={syncRevision} mailCache={mailCache} choose={item=>void open(item)} disabled={locked||busy} showImages={showImages} cache={images}><details className="li-original" key={composing?"reply":"read"} open={!composing}><summary><span className="li-avatar" aria-hidden="true">{initial(selected.sender)}</span><span><b>{person(selected.sender)}</b><small>{mailDate(selected.sent,true)}{composing?" · "+tr("Original ansehen"):""}</small></span></summary>
          {!ownCopy&&sender.id===selected.reference_id&&sender.sender!==undefined&&<p className="li-sender-check">{sender.sender?<><ShieldCheck size={14} aria-hidden="true"/>{tr("Absender geprüft:")} {sender.sender}</>:tr(sender.provider?"Absender nicht geprüft. Dieses Postfach gibt Lumen das Original nicht.":"Absender nicht geprüft")}</p>}
          <details className="li-mail-details"><summary>{tr("Details")}</summary><dl className="li-mail-meta"><dt>{tr("Von")}</dt><dd>{selected.sender}</dd><dt>{tr("An")}</dt><dd>{selected.to}</dd>{selected.cc && <><dt>CC</dt><dd>{selected.cc}</dd></>}<dt>{tr("Datum")}</dt><dd>{mailDate(selected.sent,true)}</dd></dl></details>
          <div className="li-message-actions"><span className="li-split"><button className="primary" disabled={busy || reading || !canCreate} onClick={() => void act(()=>reply("reply"))}><Reply size={16}/>{tr("Antworten")}</button>
            <details {...menu}><summary className="primary" aria-label={tr("Allen antworten oder weiterleiten")} title={tr("Allen antworten oder weiterleiten")}><ChevronDown size={15}/></summary><div className="li-message-menu" onClick={chosen}>{([["reply_all", "Allen antworten", ReplyAll], ["forward", "Weiterleiten", Forward]] as const).map(([mode, label, Icon]) => <button key={mode} disabled={busy || reading || !canCreate} onClick={() => void act(()=>reply(mode))}><Icon size={16}/>{tr(label)}</button>)}</div></details></span>
          <button className="li-discuss" aria-pressed={chatOpen} disabled={reading} onClick={toggleChat}><LumenHalo/>{tr("Mit Lumen besprechen")}</button>
          <span className="li-actions-end"><button className="li-icon" disabled={busy||reading||locked||!canCreate} aria-label={tr("Archivieren")} title={tr("Archivieren")} onClick={()=>moveSelected("archive")}><Archive size={18}/></button>
          {bin&&!remote&&selected.folder===chosenFolder ? <button className="li-icon" disabled={busy||reading||locked||!canCreate||purge.running} aria-label={tr("Endgültig löschen")} title={tr("Endgültig löschen")} onClick={()=>forGood([selected.reference_id])}><Trash2 size={18}/></button>
          : <button className="li-icon" disabled={busy||reading||locked||!canCreate} aria-label={tr("In den Papierkorb")} title={tr("In den Papierkorb")} onClick={()=>moveSelected("trash")}><Trash2 size={18}/></button>}
          <button className="li-icon" disabled={busy || reading} aria-label={tr("Später / Nachfassen")} title={tr("Später / Nachfassen")} aria-pressed={organizing} onClick={startOrganizing}><Clock size={18}/></button>
          <details {...menu}>
            <summary aria-label={tr("Mehr")} title={tr("Mehr")}><MoreHorizontal size={18}/></summary>
            <div className="li-message-menu" onClick={chosen}>
              <h3>{tr("Ordnen")}</h3>
              <button disabled={busy||reading||locked||!canCreate} aria-pressed={tagging} onClick={()=>setTagging(v=>!v)}><Tag size={16}/>{tr('Labels')}</button>
              {spamButton([selected])}
              <h3>{tr("Weitergeben")}</h3>
              {([["note","In Notes speichern"],["project","Zum Projekt hinzufügen"]] as const).map(([target,label])=><button key={target} disabled={busy||reading||!canCreate} onClick={()=>setHandoff({target})}>{tr(label)}</button>)}
              <button disabled={busy||reading||!canCreate} onClick={()=>onMaterial("task",selected)}>{tr("Aufgabe erstellen")}</button>
              <button disabled={busy||reading||!canCreate} onClick={()=>onMaterial("event",selected)}>{tr("Termin erstellen")}</button>
              <button disabled={busy||reading||!canCreate} onClick={()=>setHandoff({target:"project_task"})}>{tr("Projektaufgabe erstellen")}</button>
              {(!remote||selected.folder==="INBOX")&&<><h3>{tr("Automatisch")}</h3>
              <button disabled={busy||reading||locked||!canCreate} onClick={()=>setAlways(true)}><Repeat2 size={16}/>{tr('Immer so machen …')}</button></>}
            </div>
          </details></span></div>
          {links.filter(link=>link.kind==="rule").map(link=><p className="li-mail-auto" key={link.run}><Repeat2 size={16}/><span>{tr("Regel")} „{link.title}“ {tr(link.state==="completed"?"hat diese Mail bearbeitet.":link.state==="failed"?"konnte diese Mail nicht bearbeiten.":"bearbeitet diese Mail.")}</span><a className="button" href={"?app=code&entry="+link.id}>{tr("Verlauf")}</a></p>)}
          {links.some(link=>link.kind!=="rule")&&<p className="li-mail-links"><span>{tr("Verknüpft")}</span>{links.filter(link=>link.kind!=="rule").map((link,index)=><a className="button" key={link.kind+link.id+index} href={link.kind==="task"?"?app=inbox&inbox_task="+link.id:link.kind==="event"?"?app=inbox&calendar="+link.calendar+"&event="+link.id:link.url}>{tr(linkNames[link.kind])}{link.title?": "+link.title:""}</a>)}</p>}
          <InChat closed kind="mail" id={selected.reference_id} title={selected.subject}/>
          {!!selected.labels?.length&&<div className="li-mail-labels">{selected.labels.map(name=><span key={name}>{name}<button disabled={busy||locked||!canCreate} aria-label={tr('Label entfernen')+': '+name} onClick={()=>void act(()=>labelMessage(selected.labels!.filter(value=>value!==name)))}>×</button></span>)}</div>}
        {tagging&&<form className="li-label-add" onSubmit={e=>{e.preventDefault();if(!canCreate||locked||busy)return;if(newLabel.trim())void act(()=>labelMessage([...(selected.labels||[]),newLabel.trim()]));}}><label>{tr('Label hinzufügen')}<input autoFocus list="inbox-known-labels" maxLength={100} value={newLabel} onChange={e=>setNewLabel(e.target.value)}/></label><datalist id="inbox-known-labels">{labelRows.map(label=><option key={label.name} value={label.name}/>)}</datalist><button disabled={busy||locked||!canCreate||!newLabel.trim()}>{tr('Hinzufügen')}</button></form>}
        {organizing && <form className="li-notice" onSubmit={e => { e.preventDefault(); void act(async () => {
            const result = await api<InboxMessage>("/inbox/messages/" + selected.reference_id, { revision: organizationRevision, snoozed_until: snooze ? new Date(snooze).toISOString() : null, followup_at: followup ? new Date(followup).toISOString() : null, wait_for_reply: waiting }, "PATCH"); update([result]); setOrganizing(false);
          }); }}><label>{tr("Bis dahin zurückstellen")}<input type="datetime-local" value={snooze} onChange={e => setSnooze(e.target.value)}/></label><label>{tr("Nachfassen am")}<input type="datetime-local" value={followup} onChange={e => setFollowup(e.target.value)}/></label><label className="check"><input type="checkbox" checked={waiting} onChange={e => setWaiting(e.target.checked)}/>{tr("Ich warte auf eine Antwort")}</label><div className="inline-actions"><button disabled={busy||locked}>{tr("Merken")}</button><button type="button" onClick={() => setOrganizing(false)}>{tr("Abbrechen")}</button></div></form>}
          {reading ? <Loading label={tr("Nachricht wird geladen …")}/> : <>{!!selected.external_images?.length&&!showImages&&<p className="li-mail-image-control"><ShieldCheck size={16}/><span>{tr("Bilder sind ausgeblendet. So erfährt der Absender nicht, dass du die Mail geöffnet hast.")}</span><button onClick={()=>setShowImages(true)}>{tr("Bilder laden")}</button></p>}{!embedded ? <ContextTranslation canCreate={canCreate} source={selected.subject}><InboxMailBody html={selected.body_html} text={selected.body} images={selected.external_images || []} message={selected.reference_id} showImages={showImages} cache={images} collapseQuotes/></ContextTranslation> : <InboxMailBody html={selected.body_html} text={selected.body} images={selected.external_images || []} message={selected.reference_id} showImages={showImages} cache={images}/ >}{selected.truncated && <p className="muted">{tr("Sehr langer Nachrichtentext wurde gekürzt. Das Original bleibt im Postfach erhalten.")}</p>}
          {!!selected.attachments?.length && <div className="li-attachments"><h3>{tr("Anhänge")}</h3>{selected.attachments.map(a => remote ? <div key={a.id} className="li-row"><span>{a.name}</span></div> : <div key={a.id} className="li-row"><button disabled={busy||reading||!canCreate} onClick={()=>setAttachment(a)}>{a.name} · {tr("Öffnen / Ablegen")}</button><a className="button" href={"/api/inbox/accounts/" + selected.account_id + "/messages/" + selected.uid + "/attachments/" + a.id + "?validity=" + selected.validity + "&folder=" + encodeURIComponent(selected.folder)} download><Download size={16}/>{a.name} <small title={tr("Übertragungsgröße beim Mailanbieter")}>≈ {new Intl.NumberFormat(locale(), { style: "unit", unit: a.size<1024?"byte":a.size<1024**2?"kilobyte":"megabyte", maximumFractionDigits: 1 }).format(a.size/(a.size<1024?1:a.size<1024**2?1024:1024**2))}</small></a></div>)}{remote&&selected.view_url&&<a href={selected.view_url} target="_blank" rel="noopener noreferrer"><ExternalLink size={16}/>{tr("In Gmail öffnen")}</a>}</div>}

          {showImages&&!selected.body_html&&!!selected.external_images?.length&&<div className="li-mail-images">{selected.external_images.map((img,index)=><img key={index} src={"/api/inbox/messages/"+selected.reference_id+"/images/"+index} alt={img.alt||tr("Externes Bild – möglicherweise nicht verfügbar")} loading="lazy" referrerPolicy="no-referrer"/>)}</div>}
</>}</details>
          {composing&&<MailComposer userId={userId} key={intent.token} initial={intent} accounts={accounts} canCreate={canCreate&&!chatDirty&&!accessDenied} inline onDirty={setComposeDirty} onSaved={value=>{setComposeDraft(value);onSaved(value);}} onClose={closeIntent} controller={controller}/>}
          </InboxThread>
        </div> : <div className="li-empty">{reading?<Loading label={tr("Nachricht wird geladen …")}/>:<><MailOpen size={28}/><h3>{tr("Deine Post im Blick")}</h3><p>{tr("Wähle eine Nachricht. Antworten, Anhänge und nächste Schritte bleiben hier zusammen.")}</p></>}</div>}
      </fieldset>
      {selected&&!reading&&(!composing||composeDraft)&&<InboxChat key={composing?intent.id:selected.reference_id} scope={composing?{area:"drafts",resource:composeDraft?.id||intent.id,title:intent.subject}:{area:"mail",resource:selected.reference_id,title:selected.subject}} message={composing?undefined:selected} canCreate={canCreate} visible={chatOpen} close={closeChat} onDirty={setChatDirty} onCompose={onCompose} onComplete={composing?()=>void controller.current?.look():undefined} beforeSend={composing?()=>controller.current!.flush():undefined} applyToMail={composing&&composeDraft?.state==="pending"?body=>controller.current?.apply(body):undefined}/>}
    </div>
    {attachment&&selected&&<InboxAttachment message={selected.reference_id} part={attachment.id} name={attachment.name} close={()=>setAttachment(null)}/>}
    {always&&selected&&<Suspense fallback={null}><InboxAlways key={selected.reference_id} message={selected} close={()=>setAlways(false)} saved={onRule} manual={()=>onMaterial("rule",selected)}/></Suspense>}
    {handoff&&selected&&<InboxHandoff key={selected.reference_id+handoff.target+(handoff.analysis||"")} message={selected.reference_id} target={handoff.target} analysis={handoff.analysis} close={()=>setHandoff(null)}/>}
  </section>;
}
