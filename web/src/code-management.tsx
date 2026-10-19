import {useEffect,useRef,useState} from 'react';
import {ArchiveRestore,Trash2} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {editBody,type Entry} from './code-library';

/** One reviewed, revision-bound archive intent for every collection surface. */
export function CodeTrashAction({entry,changed,before,disabled=false}:{entry:Entry;changed:()=>void;before?:()=>boolean;disabled?:boolean}) {
  const [intent,setIntent]=useState<Entry|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const pending=useRef(false),dialog=useRef<HTMLDialogElement>(null),control=useRef<HTMLButtonElement>(null),alive=useRef(true),current=useRef(entry);
  current.current=entry;
  useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
  useEffect(()=>{if(intent)dialog.current?.showModal();},[intent]);
  async function act(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError('');try{await fn();}catch(e){if(alive.current)setError((e as Error).message);}finally{pending.current=false;if(alive.current)setBusy(false);}}
  function dismiss(){dialog.current?.close();setIntent(null);setError('');control.current?.focus();}
  const title=tr(entry.archived?'Wiederherstellen':'In den Papierkorb');
  return <><button ref={control} type="button" className="secondary lc-quiet" aria-label={title+': '+entry.title} disabled={disabled||busy} onClick={()=>{if(before&&!before())return;void act(async()=>{const fresh=await api<Entry>('/code-library/'+entry.id);if(!alive.current||current.current.id!==entry.id||current.current.revision!==entry.revision)return;if(fresh.revision!==entry.revision)throw new Error(tr('Eintrag inzwischen geändert. Bitte neu laden.'));setIntent(fresh);});}}>{entry.archived?<ArchiveRestore size={16}/>:<Trash2 size={16}/>}<span>{title}</span></button>
    {error&&!intent&&<p className="error" role="alert">{error}</p>}
    {intent&&<dialog ref={dialog} className="lc-dialog lc-app-review lc-code-trash" aria-labelledby={'trash-'+entry.id} onCancel={e=>{e.preventDefault();if(!busy)dismiss();}}><h2 id={'trash-'+entry.id}>{title}</h2><p>{intent.title}</p><p>{tr(intent.archived?'Der Eintrag kehrt in die Sammlung zurück. Automatische Starts bleiben pausiert.':'Originaldateien und bisherige Ergebnisse bleiben erhalten. Du kannst den Eintrag im Papierkorb wiederherstellen.')}</p>{error&&<p className="error" role="alert">{error}</p>}<div className="lc-actions"><button className="secondary" disabled={busy} onClick={dismiss}>{tr('Abbrechen')}</button><button className="primary" disabled={busy} onClick={()=>void act(async()=>{await api('/code-library/'+intent.id,editBody(intent,{archived:!intent.archived}),'PUT');if(!alive.current||current.current.id!==intent.id)return;dismiss();changed();})}>{title}</button></div></dialog>}
  </>;
}
