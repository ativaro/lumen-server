import {tr} from './i18n';
import {useEffect,useRef,useState} from 'react';
import {Clipboard,FileText,FolderOpen,MessageCircle,Paperclip,Upload,X} from 'lucide-react';
import {api,type Profile} from './api';
import {uploadDrive} from './drive-upload';
import {dropped,pasted} from './chat-files';
export type Attachment={id:string;kind:'note'|'file'|'conversation';revision:number;mode:'reference'|'copy';title:string};
type Source=Attachment&{supported:boolean;inspectable?:boolean;reason:string};
/** How many attachments a request to Lumen takes (`task_create.rs`). */
export const MOST=20;
export function ContextPicker({value,change,maxItems=MOST,onBusy,kinds=['file','note','conversation'],referenceOnly=false,label='Kontext anhängen'}:{value:Attachment[];change:(value:Attachment[])=>void;maxItems?:number|null;onBusy?:(busy:boolean)=>void;kinds?:Attachment['kind'][];referenceOnly?:boolean;label?:string}){
 const dialog=useRef<HTMLDialogElement>(null),button=useRef<HTMLButtonElement>(null),fileInput=useRef<HTMLInputElement>(null),request=useRef<AbortController|null>(null),current=useRef(value),alive=useRef(true);
 current.current=value;
 const [open,setOpen]=useState(false),[kind,setKind]=useState<Attachment['kind']>('file'),[query,setQuery]=useState(''),[rows,setRows]=useState<Source[]>([]),[next,setNext]=useState<number|null>(null);
 const [selected,setSelected]=useState<(Attachment&{text?:string;truncated?:boolean})|null>(null),[mode,setMode]=useState<'reference'|'copy'>('reference'),[error,setError]=useState(''),[busy,setBusy]=useState(false),[uploading,setUploading]=useState(false),[progress,setProgress]=useState('');
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;request.current?.abort();};},[]);
 useEffect(()=>{onBusy?.(uploading);return()=>onBusy?.(false);},[uploading,onBusy]);
 function close(){if(uploading)return;request.current?.abort();dialog.current?.close();setOpen(false);}
 function show(){dialog.current?.showModal();setOpen(true);}
 function add(item:Attachment){const items=[...current.current.filter(v=>v.id!==item.id||v.kind!==item.kind),item];current.current=items;change(items);}
 async function load(offset=0){
  request.current?.abort();const controller=new AbortController();request.current=controller;setBusy(true);setError('');setSelected(null);
  try{const page=await api<{items:Source[];next_offset:number|null}>('/context/sources?'+new URLSearchParams({offset:String(offset),kind,query}),undefined,undefined,controller.signal);if(!controller.signal.aborted){setRows(old=>offset?[...old,...page.items]:page.items);setNext(page.next_offset);}}
  catch(e){if(!controller.signal.aborted)setError((e as Error).message);}
  finally{if(!controller.signal.aborted)setBusy(false);}
 }
 useEffect(()=>{if(!open)return;setRows([]);setNext(null);const timer=setTimeout(()=>void load(),query?200:0);return()=>{clearTimeout(timer);request.current?.abort();};},[open,kind,query]);
 async function choose(row:Source){
  request.current?.abort();const controller=new AbortController();request.current=controller;setBusy(true);setError('');setSelected(null);setMode('reference');
  try{const preview=await api<Attachment&{text?:string;truncated?:boolean}>(row.kind==='file'?'/context/capability':'/context/preview',{id:row.id,kind:row.kind,revision:row.revision,mode:'reference'},undefined,controller.signal);if(!controller.signal.aborted)setSelected({...preview,kind:row.kind});}
  catch(e){if(!controller.signal.aborted)setError((e as Error).message);}
  finally{if(!controller.signal.aborted)setBusy(false);}
 }
 async function upload(files:File[]){
  if(!files.length||uploading)return;
  show();request.current?.abort();setBusy(false);setError('');setSelected(null);
  if(maxItems!==null&&current.current.length+files.length>maxItems){setError(tr('Zu viele Anhänge. Bitte zuerst einen Anhang entfernen.'));return;}
  setUploading(true);
  try{const profile=await api<Profile>('/me');for(const file of files){
   const saved=await uploadDrive<{id:string;version:number;name:string}>(file,profile.user.id,null,undefined,(done,total)=>{if(alive.current)setProgress(file.name+' · '+(total?Math.round(done/total*100):100)+' %');},undefined,true); // a name already taken is numbered, "plan (2).txt", as everywhere
   if(!alive.current)return;add({id:saved.id,kind:'file',revision:saved.version,title:saved.name,mode:'reference'});
  }if(alive.current){dialog.current?.close();setOpen(false);}}
  catch(e){if(alive.current)setError((e as Error).message);}
  finally{if(alive.current){setUploading(false);setProgress('');}}
 }
 async function clipboard(){
  setError('');
  try{
   if(!navigator.clipboard?.read)throw Error(tr('Bitte mit Strg+V oder ⌘V in das Eingabefeld einfügen.'));
   const items=await navigator.clipboard.read(),files:File[]=[];
   for(const item of items){const type=item.types.find(t=>t.startsWith('image/'))||item.types.find(t=>t==='text/plain');if(!type)continue;const blob=await item.getType(type),suffix=type==='text/plain'?'txt':type.split('/')[1].replace('jpeg','jpg');files.push(new File([blob],'Zwischenablage-'+new Date().toISOString().replace(/[:.]/g,'-')+'.'+suffix,{type}));}
   if(!files.length)throw Error(tr('Die Zwischenablage enthält kein Bild und keinen Text.'));
   if(dialog.current?.open)await upload(files);
  }catch{setError(tr('Zwischenablage nicht verfügbar. Bitte mit Strg+V oder ⌘V einfügen oder eine Datei auswählen.'));}
 }
 // Pasted into the input, and dragged onto it or onto the area marked `data-drop` around it. A folder is no file: it
 // is kept from opening in the browser and says so.
 useEffect(()=>{const form=button.current?.closest('form');if(!form)return;const area=button.current!.closest<HTMLElement>('[data-drop]')??form;
  const paste=(e:ClipboardEvent)=>{const files=e.clipboardData?pasted(e.clipboardData,tr('Bild')):[];if(!files.length)return;e.preventDefault();if(!uploading)void upload(files);};
  const over=(e:DragEvent)=>{if(e.dataTransfer?.types.includes('Files'))e.preventDefault();};
  const drop=(e:DragEvent)=>{if(!e.dataTransfer?.types.includes('Files'))return;e.preventDefault();if(uploading)return;const files=dropped(e.dataTransfer);if(files.length)void upload(files);else{show();setError(tr('Ein Ordner lässt sich nicht senden, nur einzelne Dateien.'));}};
  form.addEventListener('paste',paste);area.addEventListener('dragover',over);area.addEventListener('drop',drop);
  return()=>{form.removeEventListener('paste',paste);area.removeEventListener('dragover',over);area.removeEventListener('drop',drop);};},[uploading,maxItems,change]);
 return <>
  <button ref={button} type="button" className="composer-tool" aria-label={tr(label)} onClick={show}><Paperclip size={20}/>{referenceOnly&&tr(label)}{value.length>0&&<small>{value.length}</small>}</button>
  <dialog ref={dialog} className="context-dialog" onClose={()=>{request.current?.abort();setOpen(false);}} onCancel={e=>{if(uploading)e.preventDefault();else close();}}>
   <div className="section-title"><h2>{tr('Anhänge für Lumen')}</h2><button type="button" disabled={uploading} aria-label={tr('Kontext schließen')} onClick={close}><X/></button></div>
   <p className="muted">{tr('Dateien auswählen oder Bilder direkt in das Eingabefeld einfügen. Uploads bleiben in deinem persönlichen Lumen Drive.')}</p>
   <div className="context-actions"><button type="button" disabled={uploading} onClick={()=>fileInput.current?.click()}><Upload size={16}/>{tr('Datei hochladen')}</button><button type="button" disabled={uploading} onClick={()=>void clipboard()}><Clipboard size={16}/>{tr('Aus Zwischenablage')}</button></div>
   <input ref={fileInput} type="file" multiple hidden onChange={e=>{const files=Array.from(e.target.files||[]);e.target.value='';void upload(files);}}/>
   {progress&&<p role="status">{progress}</p>}
   {error&&<p role="alert" className="error">{error}</p>}
   {value.map((item,i)=><div className="list-row" key={item.kind+item.id}><span>{item.title} · {item.mode==='copy'?tr('Kopie'):tr('Verknüpfung')} · v{item.revision}</span><button type="button" disabled={uploading} aria-label={tr('Entfernen: ')+item.title} onClick={()=>change(value.filter((_,index)=>index!==i))}><X size={16}/></button></div>)}
   <div className="context-actions" aria-label={tr('Quellen')}>
    {([['file','Lumen Drive',FolderOpen],['note','Lumen Notes',FileText],['conversation','Gespräche',MessageCircle]] as const).filter(([key])=>kinds.includes(key)).map(([key,title,Icon])=><button type="button" key={key} aria-pressed={kind===key} disabled={uploading} onClick={()=>setKind(key)}><Icon size={16}/>{tr(title)}</button>)}
   </div>
   <label>{tr('Quelle suchen')}<input type="search" value={query} disabled={uploading} onKeyDown={e=>{if(e.key==='Enter')e.preventDefault();/* not the form around the picker */}} onChange={e=>setQuery(e.target.value)} placeholder={tr('Nach Namen suchen …')}/></label>
   {kind==='note'&&<p className="muted">{tr('Notizen zuerst in Lumen Notes für Lumen freigeben.')}</p>}
   <div className="context-source-list" aria-label={tr('Verfügbare Quellen')} aria-busy={busy}>
    {rows.map(row=><button type="button" key={row.kind+row.id} disabled={busy||uploading||(!row.supported&&!row.inspectable)} aria-pressed={selected?.id===row.id} onClick={()=>void choose(row)}>{row.title}</button>)}
    {!busy&&!rows.length&&<p className="muted">{tr('Keine passenden Quellen gefunden.')}</p>}
   </div>
   {busy&&<p role="status">{tr('Quellen werden geladen …')}</p>}
   {next!==null&&<button type="button" disabled={busy||uploading} onClick={()=>void load(next)}>{tr('Weitere Inhalte')}</button>}
   {selected&&<>
    {selected.text?<pre className="context-excerpt">{selected.text}</pre>:<p>{tr('Die Datei wird als Anhang verknüpft. Lumen kann ihren Inhalt bei Bedarf mit seinen Werkzeugen lesen.')}</p>}
    {selected.truncated&&<p className="muted">{tr('Die Vorschau zeigt nur den ersten Abschnitt.')}</p>}
    {!referenceOnly&&<fieldset><legend>{tr('So verwenden')}</legend><label><input type="radio" name="context-mode" checked={mode==='reference'} onChange={()=>setMode('reference')}/>{tr('Verknüpfung: nur solange diese Version verfügbar und freigegeben ist')}</label><label><input type="radio" name="context-mode" checked={mode==='copy'} onChange={()=>setMode('copy')}/>{tr('Textkopie: den gelesenen Inhalt im Auftrag speichern; Änderungen oder Löschen der Quelle entfernen die Textkopie nicht')}</label></fieldset>}
    <button type="button" className="primary" disabled={uploading||(maxItems!==null&&value.length>=maxItems)} onClick={()=>{add({id:selected.id,kind:selected.kind,revision:selected.revision,title:selected.title,mode:referenceOnly?'reference':mode});close();}}>{tr(referenceOnly?'Quelle auswählen':'Als Anhang hinzufügen')}</button>
   </>}
  </dialog>
 </>;
}
