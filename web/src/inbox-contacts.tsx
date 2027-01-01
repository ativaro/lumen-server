import {BridgeContacts} from "./inbox-bridge-contacts";
import { InChat } from "./chat-links";
import {Loading} from "./loading";
import {useEffect,useRef,useState} from 'react';
import {ArrowLeft,Check,Mail,MoreHorizontal,Phone,Plus,Search,Star,Trash2,UserRound} from 'lucide-react';
import {api} from './api';
import type {InboxAccount} from './inbox-accounts';
import {InboxRecipientGroups} from './inbox-recipient-groups';
import {tr} from './i18n';
import {usePurge} from './purge';
import type {InboxScope} from './inbox-chat';

export type Contact={id:string;revision:number;name:string;email:string;organization:string;phone:string;note:string;favorite:boolean;trashed:boolean};
type Suggestion={id:string;name:string;email:string;organization?:string;phone?:string;source:string;reference_id?:string};
type Person=Contact&{origin?:string;reference_id?:string};
const blank=():Contact=>({id:crypto.randomUUID(),revision:0,name:'',email:'',organization:'',phone:'',note:'',favorite:false,trashed:false});
const fields=(value:Contact):Contact=>Object.fromEntries(Object.keys(blank()).map(key=>[key,value[key as keyof Contact]??(key==='trashed'?false:'')])) as Contact;

export function InboxContacts({accounts,canCreate,onDirty,onContext,compose,initialId,onSelect,assist,refreshKey}:{accounts:InboxAccount[];canCreate:boolean;onDirty:(v:boolean)=>void;onContext:(v:InboxScope)=>void;compose:(email:string)=>void;initialId?:string|null;refreshKey?:number;onSelect?:(id:string|null)=>void;assist?:(prompt:string,resource?:string)=>void}){
 const paired=accounts.filter(a=>a.preferences?.bridge);
 const [view,setView]=useState('contacts'),[filter,setFilter]=useState('all'),[query,setQuery]=useState('');
 const [rows,setRows]=useState<Person[]>([]),[next,setNext]=useState<string|null>(null),[limited,setLimited]=useState(false),[loading,setLoading]=useState(true),[reload,setReload]=useState(0);
 const [selected,setSelected]=useState<Person|null>(null),[draft,setDraft]=useState<Contact|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[confirmTrash,setConfirmTrash]=useState(false),[more,setMore]=useState(false),[groupDirty,setGroupDirty]=useState(false);
 const alive=useRef(true),pending=useRef(false),controller=useRef<AbortController|null>(null),request=useRef(0),nameInput=useRef<HTMLInputElement>(null);
 const dirty=!!draft&&(draft.revision===0?!!(draft.name||draft.email||draft.organization||draft.phone||draft.note):JSON.stringify(draft)!==JSON.stringify(fields(selected!)));
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;controller.current?.abort();};},[]);
 useEffect(()=>{onDirty(dirty||busy||groupDirty);return()=>onDirty(false);},[dirty,busy,groupDirty,onDirty]);
 useEffect(()=>onContext({area:'contacts',resource:selected&&!selected.origin?selected.id:null,title:selected?.name}),[selected?.id,selected?.revision,onContext]);
 useEffect(()=>{if(draft)nameInput.current?.focus();},[draft?.id]);
 async function act(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError('');try{await fn();}catch(e){if(alive.current)setError((e as Error).message);}finally{pending.current=false;if(alive.current)setBusy(false);}}
 async function load(after?:string){
  controller.current?.abort();const c=new AbortController();controller.current=c;const generation=++request.current;setLoading(true);
  try{
   if(filter==='suggestions'){
    const result=await api<{items:Suggestion[];limited:boolean}>('/inbox/contacts/discovered?query='+encodeURIComponent(query),undefined,undefined,c.signal);
    if(c.signal.aborted||generation!==request.current)return;
    setRows(result.items.map(v=>({...blank(),...v,origin:v.source})));setNext(null);setLimited(result.limited);
   }else{
    const params=new URLSearchParams({search:query,trash:String(filter==='trash'),favorite:String(filter==='favorites'),...(after?{after}:{})});
    const result=await api<{items:Contact[];next:string|null}>('/inbox/contacts?'+params,undefined,undefined,c.signal);
    if(c.signal.aborted||generation!==request.current)return;
    setRows(old=>after?[...old,...result.items.filter(r=>!old.some(o=>o.id===r.id))]:result.items);setNext(result.next);setLimited(false);
   }
  }catch(e){if(!c.signal.aborted&&alive.current)setError((e as Error).message);}finally{if(!c.signal.aborted&&alive.current)setLoading(false);}
 }
 useEffect(()=>{if(view!=='contacts')return;setError('');const timer=setTimeout(()=>void load(),120);return()=>{clearTimeout(timer);controller.current?.abort();};},[query,filter,view,reload,refreshKey]);
 useEffect(()=>{if(!initialId||selected?.id===initialId)return;const c=new AbortController();void api<Contact>('/inbox/contacts/'+initialId,undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted){setSelected(value);setView('contacts');setFilter(value.trashed?'trash':'all');}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[initialId]);
 useEffect(()=>{if(!refreshKey||!selected||selected.origin||draft)return;const c=new AbortController();void api<Contact>('/inbox/contacts/'+selected.id,undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted)setSelected(value);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[refreshKey]);
 const purge=usePurge('contacts',()=>{choose(null);setReload(v=>v+1);});
 function purgeNow(target:{all:true}|{ids:string[]}){void act(()=>purge.ask(target));}
 function choose(person:Person|null){setSelected(person);setDraft(null);setConfirmTrash(false);setMore(false);setError('');onSelect?.(person&&!person.origin?person.id:null);}
 function tab(value:string){setView(value);choose(null);setGroupDirty(false);}
 function discard(){if(!dirty||confirm(tr('Ungespeicherte Änderungen verwerfen?')))setDraft(null);}
 async function save(){if(!draft)return;const value=await api<Contact>('/inbox/contacts'+(draft.revision?'/'+draft.id:''),fields(draft),draft.revision?'PUT':'POST');if(!alive.current)return;setDraft(null);choose(value);setFilter('all');setReload(v=>v+1);}
 async function archive(){if(!selected)return;const value=await api<Contact>('/inbox/contacts/'+selected.id+(selected.trashed?'/restore':'?revision='+selected.revision),selected.trashed?{revision:selected.revision}:undefined,selected.trashed?'POST':'DELETE');if(!alive.current)return;choose(value);setFilter(value.trashed?'trash':'all');setReload(v=>v+1);}
 async function favorite(){if(!selected)return;const value=await api<Contact>('/inbox/contacts/'+selected.id,{...fields(selected),favorite:!selected.favorite},'PUT');if(alive.current){choose(value);setReload(v=>v+1);}}
 async function reloadContact(){if(dirty&&!confirm(tr('Ungespeicherte Änderungen verwerfen und den aktuellen Kontakt laden?')))return;if(selected&&!selected.origin){const value=await api<Contact>('/inbox/contacts/'+selected.id);if(alive.current)choose(value);}setReload(v=>v+1);}
 function withLumen(text:string){if(!selected||!assist)return;const details=selected.origin?'\n'+JSON.stringify({name:selected.name,email:selected.email,organization:selected.organization,phone:selected.phone}):'';assist(text+details,selected.origin?undefined:selected.id);}
 return <section className="li-contacts" aria-label={tr('Kontakte')}>
  <div className="li-pagehead"><div><h2>{tr('Kontakte')}</h2><p>{tr('Menschen, mit denen du in Verbindung bleibst.')}</p></div><button className="primary" disabled={!canCreate||busy||dirty||groupDirty} onClick={()=>{choose(null);setView('contacts');setDraft(blank());}}><Plus size={16}/>{tr('Neuer Kontakt')}</button></div>
  <nav className="li-contact-tabs" aria-label={tr('Kontaktbereiche')}>{[['contacts','Adressbuch'],...(paired.length?[['proton','Proton']]:[]),['groups','Gruppen']].map(([id,title])=><button key={id} disabled={dirty||busy||groupDirty} aria-pressed={view===id} onClick={()=>tab(id)}>{tr(title)}</button>)}</nav>
  {error&&<p className="error" role="alert">{error}<button disabled={busy} onClick={()=>void act(reloadContact)}>{tr('Neu laden')}</button></p>}
  {view==='proton'?<BridgeContacts accounts={paired} canCreate={canCreate} onDirty={setGroupDirty}/>:view==='groups'?<InboxRecipientGroups expanded canCreate={canCreate} onDirty={setGroupDirty}/>:<div className="li-contact-grid" data-selected={!!selected||!!draft}>
   <aside className="li-contact-list" aria-label={tr('Kontaktliste')}>
    <label className="li-search"><Search size={17}/><input type="search" aria-label={tr('Kontakte durchsuchen')} placeholder={tr('Name, E-Mail, Firma …')} disabled={dirty||busy} value={query} onChange={e=>setQuery(e.target.value)}/></label>
    <div className="li-contact-filters" aria-label={tr('Kontakte filtern')}>{[['all','Alle'],['favorites','Favoriten'],['suggestions','Vorschläge'],['trash','Papierkorb']].map(([id,title])=><button key={id} disabled={dirty||busy} aria-pressed={filter===id} onClick={()=>{choose(null);setFilter(id);}}>{tr(title)}</button>)}</div>
    {filter==='trash'&&!query&&rows.length>0&&<button disabled={!canCreate||busy||dirty} onClick={()=>purgeNow({all:true})}><Trash2 size={16}/>{tr('Papierkorb leeren')}</button>}
    {loading&&!rows.length&&<Loading label={tr("Kontakte werden geladen …")}/>}
    {!loading&&!rows.length&&<p className="li-empty">{tr(query?'Keine passenden Kontakte.':filter==='trash'?'Der Papierkorb ist leer.':filter==='suggestions'?'Keine weiteren Kontakte aus deinen Verbindungen.':filter==='favorites'?'Noch keine Favoriten.':'Noch keine Kontakte. Lege deinen ersten Kontakt an.')}</p>}
    <div className="li-contact-rows" aria-busy={loading}>{rows.map(person=><button className="li-contact-row" key={person.id} disabled={dirty||busy} aria-pressed={selected?.id===person.id} onClick={()=>choose(person)}><span className="li-avatar" aria-hidden="true">{person.name.split(' ').map(v=>v[0]).slice(0,2).join('')}</span><span><strong>{person.name}</strong><small>{person.organization||person.email}</small></span>{person.favorite&&<Star size={14} aria-label={tr('Favorit')}/>}</button>)}</div>
    {next&&<button disabled={loading||busy||dirty} onClick={()=>void load(next)}>{tr('Mehr laden')}</button>}{limited&&<p className="muted">{tr('Suche nach einer Person, um weitere Vorschläge zu finden.')}</p>}
   </aside>
   <section className="li-contact-detail" aria-label={tr(draft?'Kontakt bearbeiten':'Kontaktansicht')}>
    {(selected||draft)&&<button className="li-contact-back" disabled={busy} onClick={()=>{if(draft)discard();else choose(null);}}><ArrowLeft size={16}/>{tr(draft?'Bearbeitung schließen':'Alle Kontakte')}</button>}
    {draft?<form onSubmit={e=>{e.preventDefault();void act(save);}}><h3>{tr(draft.revision?'Kontakt bearbeiten':'Neuer Kontakt')}</h3><fieldset disabled={busy||!canCreate}>
     <label>{tr('Name')}<input ref={nameInput} required maxLength={200} value={draft.name} onChange={e=>setDraft({...draft,name:e.target.value})}/></label>
     <label>{tr('E-Mail-Adresse')}<input type="email" maxLength={254} value={draft.email} onChange={e=>setDraft({...draft,email:e.target.value})}/></label>
     <div className="li-contact-fields"><label>{tr('Organisation')}<input maxLength={300} value={draft.organization} onChange={e=>setDraft({...draft,organization:e.target.value})}/></label><label>{tr('Telefon')}<input type="tel" maxLength={100} value={draft.phone} onChange={e=>setDraft({...draft,phone:e.target.value})}/></label></div>
     <label>{tr('Notiz')}<textarea rows={5} maxLength={12000} value={draft.note} onChange={e=>setDraft({...draft,note:e.target.value})}/></label>
     <label className="check"><input type="checkbox" checked={draft.favorite} onChange={e=>setDraft({...draft,favorite:e.target.checked})}/>{tr('Als Favorit merken')}</label>
     <div className="inline-actions"><button className="primary" disabled={!dirty||!draft.name.trim()}><Check size={16}/>{tr('Kontakt speichern')}</button><button type="button" onClick={discard}>{tr('Abbrechen')}</button></div>
    </fieldset></form>:selected?<>
     <header className="li-contact-person"><span className="li-avatar" aria-hidden="true">{selected.name.split(' ').map(v=>v[0]).slice(0,2).join('')}</span><div><h3>{selected.name}</h3><p>{selected.organization||tr(selected.origin==='proton'?'Proton':selected.origin?'Aus deiner Korrespondenz':'Eigenes Adressbuch')}</p></div></header>
     <div className="li-contact-actions"><button disabled={busy||!selected.email} onClick={()=>compose(selected.email)}><Mail size={16}/>{tr('Schreiben')}</button>{selected.phone&&<a className="button" href={'tel:'+encodeURIComponent(selected.phone)}><Phone size={16}/>{tr('Anrufen')}</a>}{!selected.trashed&&<button disabled={!canCreate||busy} onClick={()=>setDraft(selected.origin?{...fields(selected),id:crypto.randomUUID(),revision:0}:fields(selected))}>{tr(selected.origin?'Als Kontakt übernehmen':'Bearbeiten')}</button>}{selected.trashed&&<button disabled={!canCreate||busy} onClick={()=>setConfirmTrash(true)}>{tr("Wiederherstellen")}</button>}{selected.trashed&&<button disabled={!canCreate||busy} onClick={()=>purgeNow({ids:[selected.id]})}><Trash2 size={16}/>{tr('Endgültig löschen')}</button>}{!selected.origin&&!selected.trashed&&<button disabled={!canCreate||busy} aria-pressed={selected.favorite} aria-label={tr(selected.favorite?'Favorit entfernen':'Als Favorit merken')} onClick={()=>void act(favorite)}><Star size={17} fill={selected.favorite?'currentColor':'none'}/></button>}<button aria-label={tr('Weitere Kontaktaktionen')} aria-expanded={more} disabled={busy} onClick={()=>setMore(v=>!v)}><MoreHorizontal size={18}/></button></div>
     {more&&<div className="li-contact-more">{selected.origin?<p>{tr('Dieser Kontakt stammt aus einer Verbindung. Übernehmen erstellt eine eigene bearbeitbare Kopie; der Ursprung bleibt unverändert.')}</p>:<button disabled={!canCreate||busy} onClick={()=>setConfirmTrash(true)}><Trash2 size={16}/>{tr(selected.trashed?'Wiederherstellen':'In den Papierkorb')}</button>}{selected.reference_id&&<a href={'?app=inbox&mail='+selected.reference_id}>{tr('Originalmail öffnen')}</a>}</div>}
     {confirmTrash&&<div className="li-notice"><p>{tr(selected.trashed?'Diesen Kontakt im Adressbuch wiederherstellen?':'Der Kontakt kommt in den Papierkorb und kann wiederhergestellt werden. Verbundene Adressbücher bleiben unverändert.')}</p><div className="inline-actions"><button disabled={busy||!canCreate} onClick={()=>void act(archive)}>{tr(selected.trashed?'Wiederherstellen':'In den Papierkorb')}</button><button disabled={busy} onClick={()=>setConfirmTrash(false)}>{tr('Abbrechen')}</button></div></div>}
     <dl className="li-contact-info">{selected.email&&<><dt>{tr('E-Mail')}</dt><dd><button onClick={()=>compose(selected.email)}>{selected.email}</button></dd></>}{selected.phone&&<><dt>{tr('Telefon')}</dt><dd>{selected.phone}</dd></>}{selected.organization&&<><dt>{tr('Organisation')}</dt><dd>{selected.organization}</dd></>}</dl>
     {!selected.origin && !selected.trashed && <InChat key={selected.id} closed share={false} kind="contact" id={selected.id} title={selected.name}/>}
     {selected.note&&<section className="li-contact-note"><h4>{tr('Notiz')}</h4><p>{selected.note}</p></section>}
     {!selected.trashed&&assist&&<section className="li-contact-lumen"><h4>{tr('Mit Lumen')}</h4><p>{tr('Besprich diesen Kontakt oder bereite den nächsten Schritt vor.')}</p><div className="inline-actions">{['Gespräch vorbereiten','Kontaktdaten ergänzen','Nächster Schritt'].map(title=><button key={title} disabled={busy||dirty} onClick={()=>withLumen(tr(title)+'. '+tr('Bitte beziehe dich auf den ausgewählten Kontakt und erfinde keine Angaben.'))}>{tr(title)}</button>)}</div></section>}
    </>:<div className="li-contact-empty"><UserRound size={36}/><h3>{tr('Dein Adressbuch')}</h3><p>{tr('Wähle einen Kontakt, lege einen neuen an oder übernimm einen Vorschlag aus deinen Verbindungen.')}</p></div>}
   </section>
  </div>}
  {purge.dialog}
 </section>;
}
