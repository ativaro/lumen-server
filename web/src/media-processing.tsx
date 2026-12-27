import {useEffect,useRef,useState} from 'react';
import {X,SlidersHorizontal} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {useEngine} from './engine-program';
export type Processing={transcription:{ready:boolean;model:string;local:boolean;speakers?:boolean};generation:{model:string;provider:string};models:{id:string;name:string;provider:string}[]};
export function AudioProcessing({admin,model,change,ready,asrChanged,loaded,close}:{admin:boolean;model:string;change:(model:string)=>void;ready:boolean;asrChanged:(ready:boolean)=>void;loaded:(value:Processing)=>void;close:()=>void}) {
  const dialog=useRef<HTMLDialogElement>(null),opener=useRef(document.activeElement);
  const [value,setValue]=useState<Processing|null>(null),[error,setError]=useState(''),[loading,setLoading]=useState(true),[installing,setInstalling]=useState(false),[asrReady,setAsrReady]=useState(ready);
  useEffect(()=>{const current=dialog.current;current?.showModal();return()=>{current?.close();if(opener.current instanceof HTMLElement&&opener.current.isConnected)opener.current.focus();};},[]);
  // Without the program the list comes back empty: then the server says why, and is asked again once it is there.
  const engine=useEngine(!!value&&!value.models.length);
  useEffect(()=>{const controller=new AbortController();
    void api<Processing>('/media/processing',undefined,undefined,controller.signal).then(result=>{if(!controller.signal.aborted){setValue(result);setAsrReady(result.transcription.ready);loaded(result);}}).catch(e=>{if(!controller.signal.aborted)setError(e.message);}).finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return()=>controller.abort();
  },[!engine]);
  return <dialog ref={dialog} className="audio-processing-dialog" aria-labelledby="audio-processing-title" onCancel={event=>{event.preventDefault();if(!installing)close();}}>
    <div className="audio-dialog-heading"><div><span className="eyebrow">{tr('LUMEN AUDIO STUDIO')}</span><h2 id="audio-processing-title">{tr('Verarbeitung')}</h2></div><button disabled={installing} aria-label={tr('Verarbeitung schließen')} onClick={close}><X size={18}/></button></div>
    <section><h3>{tr('1 · Sprache erkennen')}</h3><p>{tr('Die Spracherkennung läuft lokal auf deinem Server. Die Aufnahme wird nicht an einen Cloud-Dienst gesendet.')}</p>
      <div className="audio-engine-row"><span><SlidersHorizontal size={18}/>{value?.transcription.model||'whisper.cpp'}</span><span>{tr(asrReady?'Bereit':'Nicht eingerichtet')}</span></div>
      <div className="audio-engine-row"><span><SlidersHorizontal size={18}/>{tr('Stimmen unterscheiden')}</span><span>{tr(value?.transcription.speakers?'Bereit':'Nicht eingerichtet')}</span></div>
      {asrReady&&value&&!value.transcription.speakers&&<><p className="muted">{tr('Einmalig rund 27 MB herunterladen. Danach unterscheidet Lumen die Stimmen einer Aufnahme (Stimme 1, 2 …). Lumen merkt sich keine Stimme über die Aufnahme hinaus.')}</p>{admin?<button disabled={installing} onClick={async()=>{setInstalling(true);setError('');try{await api('/speech/setup',{});const status=await api<Processing['transcription']>('/speech/status');const updated={...value,transcription:status};setValue(updated);loaded(updated);}catch(e){setError((e as Error).message);}finally{setInstalling(false);}}}>{tr(installing?'Wird installiert …':'Stimmen-Modell installieren')}</button>:<p className="muted">{tr('Die Serververwaltung kann das Stimmen-Modell installieren.')}</p>}</>}
      {!asrReady&&<><p className="muted">{tr('Einmalig rund 220 MB herunterladen. Danach macht Lumen aus Aufnahmen Text und unterscheidet ihre Stimmen.')}</p>{admin?<button disabled={installing} onClick={async()=>{setInstalling(true);setError('');try{await api('/speech/setup',{});const status=await api<Processing['transcription']>('/speech/status');setAsrReady(status.ready);asrChanged(status.ready);if(value){const updated={...value,transcription:status};setValue(updated);loaded(updated);}}catch(e){setError((e as Error).message);}finally{setInstalling(false);}}}>{tr(installing?'Sprachmodell wird installiert …':'Sprachmodell installieren')}</button>:<p className="muted">{tr('Die Serververwaltung kann das Sprachmodell installieren.')}</p>}</>}
      <p className="muted">{tr('Cloud-Spracherkennung ist derzeit nicht angebunden.')}</p>
    </section>
    <section><h3>{tr('2 · Mit Lumen aufbereiten')}</h3><p>{tr('Für Zusammenfassungen und Hörskripte nutzt Lumen deine eingerichtete KI-Anbindung. Wähle deren lokales oder Cloud-Modell.')}</p>
      <label>{tr('Text-Modell')}<select value={model} disabled={loading||!value} onChange={event=>change(event.target.value)}>
        <option value="">{tr('Kontoeinstellung')}{value?.generation.model?' · '+value.generation.model:''}</option>
        {model&&value&&!value.models.some(row=>row.id===model)&&<option value={model}>{model}</option>}
        {value?.models.map(row=><option key={row.id} value={row.id}>{row.name} · {row.provider}</option>)}
      </select></label>
      {loading&&<p role="status">{tr('Verfügbare Modelle werden geladen …')}</p>}
      {engine&&<p role="status">{engine}</p>}
      {value?.generation.provider&&<p className="muted">{tr('Anbieter')}: {value.generation.provider}</p>}
      <p className="muted">{tr('Die Auswahl gilt für neue Aufträge in dieser Sitzung. Nur gewählte Texte und Quellen werden übermittelt; der Anbieter bestimmt, wo sein Modell läuft.')}</p>
    </section>
    {error&&<p role="alert" className="error">{error}</p>}
    <div className="audio-dialog-footer"><button className="primary" disabled={installing} onClick={close}>{tr('Fertig')}</button></div>
  </dialog>;
}
