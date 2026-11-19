import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {sourceCapability} from './context-source';

type Folder={id:string;name:string;revision:number};
type File={id:string;name:string;version:number;folder_id:string|null;current:boolean;purpose:string;trashed:boolean};
export function FolderSource({value,change,onPending}:{value:Record<string,any>;change:(v:Record<string,any>)=>void;onPending:(v:boolean)=>void}){
 const [folders,setFolders]=useState<Folder[]>([]),[files,setFiles]=useState<File[]>([]),[loading,setLoading]=useState(false),[checking,setChecking]=useState(false),[ready,setReady]=useState(''),[error,setError]=useState(''),[retry,setRetry]=useState(0);
 const current=useRef(value),changed=useRef(change),pending=useRef(onPending),selected=useRef<AbortController|null>(null),generation=useRef(0);
 current.current=value;changed.current=change;pending.current=onPending;
 const folder=value.trigger.folder_id||'',revision=value.trigger.revision,key=folder+':'+revision;
 function stop(){selected.current?.abort();generation.current++;}
 async function checked(file:File,signal:AbortSignal){
  const ref={kind:'file' as const,id:file.id,revision:file.version,mode:'reference' as const};
  const [fresh,cap]=await Promise.all([api<File>('/files/'+file.id,undefined,undefined,signal),sourceCapability({...ref,title:file.name},signal)]);
  if(!cap.supported)throw Error(cap.reason||tr('Diese Quelle kann nicht gelesen werden.'));
  if(fresh.current!==true||fresh.purpose!=='user'||fresh.trashed!==false||fresh.folder_id!==folder||fresh.version!==ref.revision||cap.id!==ref.id||cap.kind!=='file'||cap.revision!==ref.revision||cap.mode!==ref.mode)throw Error(tr('Die Testdatei wurde geändert oder verschoben. Bitte erneut auswählen.'));
  return ref;
 }
 useEffect(()=>{
  const c=new AbortController();stop();setFiles([]);setReady('');setError('');setLoading(true);setChecking(false);pending.current(!!folder);
  void (async()=>{
   try{
    const rows=await api<Folder[]>('/file-folders',undefined,undefined,c.signal);if(c.signal.aborted)return;setFolders(rows);
    if(!folder){pending.current(false);return;}
    if(!rows.some(r=>r.id===folder&&r.revision===revision))throw Error(tr('Der Ordner wurde geändert oder ist nicht mehr verfügbar. Bitte erneut auswählen.'));
    // The existing files endpoint is direct; context.folder_sources is recursive.
    const result=await api<File[]>('/files?folder='+encodeURIComponent(folder),undefined,undefined,c.signal);if(c.signal.aborted)return;
    const direct=result.filter(f=>f.folder_id===folder);setFiles(direct);
    const ref=current.current.ref;
    if(ref){const file=direct.find(f=>f.id===ref.id&&f.version===ref.revision);if(!file)throw Error(tr('Die Testdatei ist nicht mehr in dieser Fassung im Ordner. Bitte erneut auswählen.'));await checked(file,c.signal);if(c.signal.aborted)return;setReady(file.id);}
    pending.current(false);
   }catch(e){if(!c.signal.aborted){setError(tr((e as Error).message));pending.current(true);}}
   finally{if(!c.signal.aborted)setLoading(false);}
  })();
  return()=>{c.abort();stop();};
 },[key,retry]);
 function chooseFolder(id:string){
  stop();setReady('');setError('');pending.current(false);const row=folders.find(f=>f.id===id);
  changed.current({...current.current,kind:'file',ref:null,trigger:{...current.current.trigger,kind:'folder',folder_id:row?.id||'',revision:row?.revision||0}});
 }
 async function chooseFile(id:string){
  stop();const token=generation.current,c=new AbortController();selected.current=c;setReady('');setError('');setChecking(true);changed.current({...current.current,ref:null});
  const file=files.find(f=>f.id===id);pending.current(!!file);
  if(!file){setChecking(false);return;}
  try{const ref=await checked(file,c.signal);if(c.signal.aborted||token!==generation.current)return;changed.current({...current.current,ref});setReady(file.id);pending.current(false);}
  catch(e){if(!c.signal.aborted&&token===generation.current)setError(tr((e as Error).message));}
  finally{if(!c.signal.aborted&&token===generation.current)setChecking(false);}
 }
 const selectedFolder=folders.find(f=>f.id===folder),validFolder=!!selectedFolder&&selectedFolder.revision===revision;
 return <section aria-label={tr('Drive-Ordner und Testdatei')}>
  <label>{tr('Drive-Ordner')}<select disabled={loading||checking} value={folder} onChange={e=>chooseFolder(e.target.value)}><option value="">{tr('Ordner auswählen')}</option>{folder&&!selectedFolder&&<option value={folder}>{tr('Bisheriger Ordner · erneut auswählen')}</option>}{folders.map(f=><option key={f.id} value={f.id}>{f.name} · {tr('Fassung')} {f.revision}</option>)}</select></label>
  {selectedFolder&&!validFolder&&<button type="button" onClick={()=>chooseFolder(selectedFolder.id)}>{tr('Aktuelle Ordnerfassung auswählen')}</button>}
  <p className="muted">{tr('Beobachtet neue oder geänderte Dateien direkt in diesem Drive-Ordner. Unterordner sind ausgeschlossen.')}</p>
  <label>{tr('Testdatei aus diesem Ordner')}<select disabled={loading||checking||!validFolder} value={value.ref?.id||''} onChange={e=>void chooseFile(e.target.value)}><option value="">{tr('Bewusst eine Testdatei auswählen')}</option>{value.ref&&!files.some(f=>f.id===value.ref.id)&&<option value={value.ref.id}>{tr('Bisherige Testdatei · erneut auswählen')}</option>}{files.map(f=><option key={f.id} value={f.id}>{f.name} · {tr('Fassung')} {f.version}</option>)}</select></label>
  {loading&&<p role="status">{tr('Ordner und Dateien werden geladen …')}</p>}{checking&&<p role="status">{tr('Testdatei und aktuelle Leserechte werden geprüft …')}</p>}
  {!loading&&validFolder&&!files.length&&<p role="status">{tr('Dieser Ordner ist leer. Du kannst den Ablauf als Entwurf speichern. Ein erfolgreicher Test ist erst mit einer echten gewählten Datei möglich.')}</p>}
  {!loading&&validFolder&&!value.ref&&files.length>0&&<p>{tr('Wähle eine echte Datei zum Testen. Ohne Testdatei bleibt der Ablauf ein noch nicht getesteter Entwurf.')}</p>}
  {ready&&value.ref&&<p role="status">{files.find(f=>f.id===ready)?.name} · {tr('Gewählte Fassung')} {value.ref.revision}</p>}
  {files.length===1000&&<p className="muted">{tr('Die Auswahl zeigt höchstens 1.000 aktuelle Dateien dieses Ordners.')}</p>}
  {error&&<p className="error" role="alert">{error} <button type="button" disabled={checking} onClick={()=>setRetry(v=>v+1)}>{tr('Neu laden')}</button></p>}
 </section>;
}
