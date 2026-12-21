import {useEffect,useRef,useState} from 'react';
import {ChevronDown,FileText,Folder,Link,MessageSquare,StickyNote,Upload,X} from 'lucide-react';
import {api,type Profile} from './api';
import {uploadDrive} from './drive-upload';
import {tr} from './i18n';
import type {ProjectReference} from './project-collections';

type Kind='file'|'note'|'conversation'|'folder'|'url';
type LinkRef={kind:Kind;resource_id:string};
/** `link` is the assignment the source comes from: itself, its conversation or the linked folder holding the file. */
export type ProjectSource={id:string;kind:'file'|'note'|'conversation';revision:number;title:string|null;eligible:boolean;reason:string;link:LinkRef};
type Found={id:string;title:string};
type Row={key:string;kind:Kind;title:string;meta:string;on:boolean;locked:boolean;source?:ProjectSource;link?:ProjectReference};
type Replacement={file:File;previous:{id:string;revision:number}};
export type ChangeSource=(path:'links'|'web-links'|'folder-exclusions',body:object,remove?:boolean)=>Promise<void>;

const kinds:Record<Kind,{icon:typeof FileText;name:string;plural:string;hint:string;keeps:string}>={
 file:{icon:FileText,name:'Datei',plural:'Dateien',hint:'Vom Gerät oder aus Lumen Drive',keeps:'Die Datei bleibt in Drive.'},
 note:{icon:StickyNote,name:'Notiz',plural:'Notizen',hint:'Aus deinen Notizen',keeps:'Die Notiz bleibt in Notes.'},
 conversation:{icon:MessageSquare,name:'Gespräch',plural:'Gespräche',hint:'Ein Gespräch mit Lumen',keeps:'Das Gespräch bleibt erhalten. Gespräche aus diesem Projekt bleiben unter „Bisherige Gespräche“.'},
 folder:{icon:Folder,name:'Drive-Ordner',plural:'Ordner',hint:'Alle Dateien eines Ordners',keeps:'Der Ordner und seine Dateien bleiben in Drive.'},
 url:{icon:Link,name:'Weblink',plural:'Weblinks',hint:'Eine Webseite',keeps:'Den Link kannst du jederzeit wieder hinzufügen.'},
};
const order=Object.keys(kinds) as Kind[];
export const sourceKey=(s:Pick<ProjectSource,'kind'|'id'|'revision'>)=>s.kind+':'+s.id+'@'+s.revision;
export const linkKey=(ref:Pick<ProjectReference,'kind'|'resource_id'>)=>ref.kind+':'+ref.resource_id;
/** What "all except …" leaves out: the source itself, whatever version is current. */
export const excludeKey=(key:string)=>key.replace(/@.*$/,'');
const linked=(ref:ProjectReference)=>ref.kind==='file'?ref.resource?.id??ref.resource_id:ref.resource_id;

export function ProjectSources(p:{
 sources:ProjectSource[];links:ProjectReference[];more:boolean;loading:boolean;busy:boolean;editable:boolean;
 selection:string[]|null;excluded:string[];all:()=>void;none:()=>void;toggle:(key:string)=>void;reading:string;error:string;invalid:boolean;
 change:ChangeSource;preview:(source:ProjectSource)=>void;open:(ref:ProjectReference)=>void;loadMore:()=>void;retry:()=>void;repair:()=>void;onDirty:(value:boolean)=>void;
}){
 const [query,setQuery]=useState(''),[filter,setFilter]=useState<Kind|'all'>('all');
 const [adding,setAdding]=useState(false),[addKind,setAddKind]=useState<Kind|''>(''),[term,setTerm]=useState(''),[url,setUrl]=useState('');
 const [found,setFound]=useState<Found[]>([]),[foundNext,setFoundNext]=useState<number|null>(null),[searching,setSearching]=useState(false);
 const [confirm,setConfirm]=useState(''),[removed,setRemoved]=useState<{title:string;undo:()=>Promise<void>}|null>(null),[failure,setFailure]=useState('');
 const [uploading,setUploading]=useState<{name:string;percent:number}|null>(null),[pending,setPending]=useState<Replacement[]|null>(null),picker=useRef<HTMLInputElement>(null);
 const [narrow,setNarrow]=useState(()=>matchMedia('(max-width:900px)').matches),[open,setOpen]=useState(false);
 const webLink=useRef(crypto.randomUUID()),search=useRef<AbortController|null>(null);
 useEffect(()=>{const media=matchMedia('(max-width:900px)');const resize=()=>setNarrow(media.matches);media.addEventListener('change',resize);return()=>media.removeEventListener('change',resize);},[]);
 useEffect(()=>{p.onDirty(adding&&!!url.trim());return()=>p.onDirty(false);},[adding,url,p.onDirty]);
 useEffect(()=>{
  if(!adding||!addKind||addKind==='url')return;
  const c=new AbortController();search.current=c;setSearching(true);setFound([]);setFoundNext(null);
  const timer=setTimeout(()=>{void api<{items:Found[];next_offset:number|null}>(`/project-collections/resources/search?kind=${addKind}&category=all&query=${encodeURIComponent(term)}`,undefined,undefined,c.signal)
   .then(r=>{if(!c.signal.aborted){setFound(r.items);setFoundNext(r.next_offset);}}).catch(e=>{if(!c.signal.aborted)setFailure(e.message);}).finally(()=>{if(!c.signal.aborted)setSearching(false);});},150);
  return()=>{clearTimeout(timer);c.abort();};
 },[adding,addKind,term]);

 const reads=(key:string)=>p.selection===null?!p.excluded.includes(excludeKey(key)):p.selection.includes(key);
 const rows:Row[]=[...p.sources.map(s=>{
  const locked=!s.eligible,gone=s.title===null,folder=s.link.kind==='folder'?p.links.find(ref=>ref.kind==='folder'&&ref.resource_id===s.link.resource_id)?.resource?.title:undefined;
  const note=locked&&!gone?tr('für Lumen gesperrt'):folder?tr('aus Ordner „{title}“').replace('{title}',folder):s.link.kind==='folder'?tr('aus einem Drive-Ordner'):'';
  return {key:sourceKey(s),kind:s.kind as Kind,title:s.title??tr('Inhalt nicht mehr verfügbar'),source:s,locked,
   meta:tr(kinds[s.kind].name)+(s.revision!=null?' · '+tr('Version')+' '+s.revision:'')+(note?' · '+note:''),
   on:s.eligible&&reads(sourceKey(s))};
 }),...p.links.filter(ref=>ref.kind==='folder'||ref.kind==='url').map(ref=>{const readable=ref.kind==='url'&&!!ref.resource?.readable,key=linkKey(ref);
  return {key,kind:ref.kind as Kind,title:ref.resource?.title||tr('Nicht verfügbar'),link:ref,locked:!readable,on:readable&&reads(key),
   meta:tr(kinds[ref.kind as Kind].name)+' · '+tr(ref.kind==='folder'?'Dateien einzeln wählbar':readable?'wird beim Fragen gelesen':'nur HTTPS-Seiten lesbar')};})];
 const needle=query.trim().toLocaleLowerCase();
 const shown=rows.filter(row=>(filter==='all'||row.kind===filter)&&row.title.toLocaleLowerCase().includes(needle));
 const plus=p.more?'+':'';

 async function run(work:()=>Promise<void>){setFailure('');try{await work();}catch(e){setFailure((e as Error).message);}}
 function close(){setAdding(false);setAddKind('');setTerm('');setUrl('');setPending(null);}
 function added(){close();setFilter('all');setQuery('');setRemoved(null);if(narrow)setOpen(true);}
 const add=(kind:Kind,id:string)=>run(async()=>{await p.change('links',{kind,resource_id:id});added();});
 const addLink=()=>run(async()=>{
  const address=url.trim();
  await p.change('web-links',{id:webLink.current,title:address.replace(/^https?:\/\//i,'').slice(0,200),url:address});
  webLink.current=crypto.randomUUID();added();
 });
 const moreFound=()=>run(async()=>{
  const c=search.current;if(!c||c.signal.aborted||foundNext===null)return;
  const r=await api<{items:Found[];next_offset:number|null}>(`/project-collections/resources/search?kind=${addKind}&category=all&query=${encodeURIComponent(term)}&offset=${foundNext}`,undefined,undefined,c.signal);
  if(!c.signal.aborted){setFound(old=>[...old,...r.items]);setFoundNext(r.next_offset);}
 });
 // Files land in "Meine Dateien" through the Drive upload; an existing name becomes a new version only when confirmed.
 const upload=(files:File[],replace?:Replacement[])=>run(async()=>{
  if(!files.length)return;setPending(null);
  const me=await api<Profile>('/me'),later:Replacement[]=[];
  try{for(const file of files){
   let previous=replace?.find(r=>r.file===file)?.previous;
   if(!replace){
    const same=(await api<{id:string;revision:number;folder_id:string|null}[]>('/files?destination=true&name='+encodeURIComponent(file.name))).find(f=>f.folder_id===null);
    if(same){later.push({file,previous:{id:same.id,revision:same.revision}});continue;}
   }
   setUploading({name:file.name,percent:0});
   const saved=await uploadDrive<{id:string}>(file,me.user.id,null,previous,(done,total)=>setUploading({name:file.name,percent:total?Math.round(done/total*100):100}));
   await p.change('links',{kind:'file',resource_id:saved.id});
  }}finally{setUploading(null);}
  if(later.length)setPending(later);else added();
 });
 // A source detaches exactly the assignment it came from; a folder keeps its other files.
 const remove=(row:Row)=>run(async()=>{
  const s=row.source,ref=s?s.link:{kind:row.kind,resource_id:row.link!.resource_id};
  if(s&&ref.kind==='folder'){
   const body={folder_id:ref.resource_id,file_id:s.id};
   await p.change('folder-exclusions',body);
   setRemoved({title:row.title,undo:()=>p.change('folder-exclusions',body,true)});
  }else{
   await p.change('links',ref,true);
   // A file is linked again by its current version; the removed link named its first one.
   const back={kind:ref.kind,resource_id:s?.kind==='file'?s.id:ref.resource_id};
   setRemoved({title:row.title,undo:()=>p.change('links',back)});
  }
  setConfirm('');
 });
 const undo=()=>run(async()=>{if(!removed)return;await removed.undo();setRemoved(null);});

 return <aside className="lpn-sources" aria-labelledby="lpn-sources-title">
  <header><h2 id="lpn-sources-title">{tr('Quellen')} <span>{rows.length}{plus}</span></h2>
   {p.editable&&<button type="button" className="primary" aria-expanded={adding} disabled={p.busy} onClick={()=>adding?close():setAdding(true)}>{tr(adding?'Schließen':'Quelle hinzufügen')}</button>}</header>
  {adding&&<div className="lpn-add"><strong>{tr('Was möchtest du hinzufügen?')}</strong>
   <div className="lpn-add-kinds">{order.map(kind=><button type="button" key={kind} aria-pressed={addKind===kind} onClick={()=>{setAddKind(kind);setTerm('');setFailure('');}}><strong>{tr(kinds[kind].name)}</strong><small>{tr(kinds[kind].hint)}</small></button>)}</div>
   {addKind==='url'&&<form onSubmit={e=>{e.preventDefault();void addLink();}}><input type="url" required autoFocus maxLength={4096} aria-label={tr('Adresse der Webseite')} placeholder="https://…" value={url} onChange={e=>setUrl(e.target.value)}/><button disabled={p.busy||!url.trim()}>{tr('Hinzufügen')}</button>
    <small>{tr('Lumen liest die Seite erst, wenn du dazu fragst. Auf dem Server wird keine Kopie gespeichert.')}</small></form>}
   {addKind==='file'&&<div className="lpn-upload"><input ref={picker} type="file" multiple hidden onChange={e=>{const files=[...e.target.files??[]];e.target.value='';void upload(files);}}/>
    <button type="button" disabled={p.busy||!!uploading} onClick={()=>picker.current?.click()}><Upload size={18} aria-hidden="true"/>{tr('Vom Gerät hochladen')}</button>
    <small>{tr('Lumen speichert die Datei in Drive unter „Meine Dateien“ und fügt sie hier als Quelle hinzu.')}</small>
    {uploading&&<div className="lpn-progress" role="status"><span><span>{tr('„{name}“ wird hochgeladen').replace('{name}',uploading.name)}</span><span>{uploading.percent} %</span></span><progress max={100} value={uploading.percent} aria-label={tr('Übertragungsfortschritt')}/></div>}
    {pending&&<div className="lpn-confirm" role="alertdialog" aria-label={tr('Bestätigung')}><span>{pending.length===1?tr('„{name}“ gibt es in Drive schon. Als neue Version speichern? Die bisherige Fassung bleibt erhalten.').replace('{name}',pending[0].file.name):tr('{count} Dateien gibt es in Drive schon. Als neue Versionen speichern? Die bisherigen Fassungen bleiben erhalten.').replace('{count}',String(pending.length))}</span>
     <span><button type="button" className="primary" autoFocus disabled={p.busy||!!uploading} onClick={()=>void upload(pending.map(r=>r.file),pending)}>{tr(pending.length===1?'Neue Version speichern':'Neue Versionen speichern')}</button><button type="button" disabled={!!uploading} onClick={()=>setPending(null)}>{tr('Abbrechen')}</button></span></div>}
   </div>}
   {addKind&&addKind!=='url'&&<div className="lpn-add-found"><input type="search" autoFocus aria-label={tr('Inhalte suchen')} placeholder={tr('Inhalte suchen …')} value={term} onChange={e=>setTerm(e.target.value)}/>
    {found.map(item=>{const has=p.links.some(ref=>ref.kind===addKind&&linked(ref)===item.id);return <button type="button" key={item.id} disabled={p.busy||has} onClick={()=>void add(addKind,item.id)}><span>{item.title}</span><strong>{tr(has?'Ist Quelle':'Hinzufügen')}</strong></button>;})}
    {searching&&<p className="muted" role="status">{tr('Inhalte werden gesucht …')}</p>}
    {!searching&&!found.length&&<p className="muted">{tr('Keine passenden Inhalte gefunden.')}</p>}
    {foundNext!==null&&<button type="button" disabled={p.busy||searching} onClick={()=>void moreFound()}>{tr('Weitere Inhalte')}</button>}</div>}
  </div>}
  {failure&&<p className="error" role="alert">{failure}</p>}
  {narrow&&<button type="button" className="lpn-source-toggle" aria-expanded={open} onClick={()=>setOpen(!open)}><span>{p.reading}</span><ChevronDown size={16} aria-hidden="true"/></button>}
  <div className="lpn-source-body" hidden={narrow&&!open}>
   <label className="lpn-search">{tr('Quellen suchen')}<input type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label>
   <div className="lpn-chips" role="group" aria-label={tr('Nach Art filtern')}>{(['all',...order.filter(kind=>rows.some(row=>row.kind===kind))] as const).map(kind=>
    <button type="button" key={kind} aria-pressed={filter===kind} onClick={()=>setFilter(kind)}>{tr(kind==='all'?'Alle':kinds[kind].plural)} {kind==='all'?rows.length+plus:rows.filter(row=>row.kind===kind).length}</button>)}</div>
   <div className="lpn-reading"><span>{p.reading}</span><span className="lpn-chips"><button type="button" aria-pressed={p.selection===null&&!p.excluded.length} onClick={p.all}>{tr('Alle')}</button><button type="button" aria-pressed={p.selection?.length===0} onClick={p.none}>{tr('Keine')}</button></span></div>
   {removed&&<div className="lpn-removed" role="status"><span>{tr('„{title}“ wurde entfernt.').replace('{title}',removed.title)}</span><button type="button" disabled={p.busy} onClick={()=>void undo()}>{tr('Zurücknehmen')}</button></div>}
   <ul className="lpn-source-list">{shown.map(row=>{const Icon=kinds[row.kind].icon;return <li key={row.key}><div className="lpn-source">
     <input type="checkbox" aria-label={tr('Lumen darf lesen')+': '+row.title} disabled={row.locked||p.loading} checked={row.on} onChange={()=>p.toggle(row.key)}/>
     <Icon size={20} aria-hidden="true"/>
     <button type="button" className="lpn-source-open" title={row.title} disabled={row.source?!row.source.eligible:!row.link?.available||p.busy} onClick={()=>row.source?p.preview(row.source):p.open(row.link!)}><strong>{row.title}</strong><small>{row.meta}</small></button>
     {p.editable&&<button type="button" className="lpn-source-remove" aria-label={tr('Aus dem Projekt entfernen')+': '+row.title} aria-expanded={confirm===row.key} disabled={p.busy} onClick={()=>setConfirm(confirm===row.key?'':row.key)}><X size={18} aria-hidden="true"/></button>}
    </div>
    {confirm===row.key&&<div className="lpn-confirm" role="alertdialog" aria-label={tr('Bestätigung')}><span>{tr('Aus diesem Projekt entfernen?')} {tr(kinds[row.kind].keeps)}</span>
     <span><button type="button" className="primary" autoFocus disabled={p.busy} onClick={()=>void remove(row)}>{tr('Entfernen')}</button><button type="button" disabled={p.busy} onClick={()=>setConfirm('')}>{tr('Abbrechen')}</button></span></div>}
   </li>;})}</ul>
   {p.loading&&<div className="lpn-skeleton" role="status" aria-label={tr('Quellen werden geladen …')}><span/><span/><span/></div>}
   {!p.loading&&!rows.length&&<p className="muted">{tr('Füge eine Datei, Notiz oder ein Gespräch hinzu.')}</p>}
   {!p.loading&&!!rows.length&&!shown.length&&<p className="muted" role="status">{tr('Keine Quelle passt zu dieser Auswahl.')}</p>}
   {p.more&&<button type="button" disabled={p.loading} onClick={p.loadMore}>{tr('Weitere Quellen')}</button>}
   {p.error&&<p className="error" role="alert">{p.error}<button type="button" onClick={p.retry}>{tr('Erneut laden')}</button></p>}
   {p.invalid&&<p role="alert">{tr('Eine gewählte Quelle fehlt oder ist gesperrt. Bitte Auswahl prüfen.')}<button type="button" onClick={p.repair}>{tr('Auswahl aktualisieren')}</button></p>}
  </div>
 </aside>;
}
