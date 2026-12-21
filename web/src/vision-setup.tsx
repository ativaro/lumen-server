import {useEffect, useRef, useState} from 'react';
import {ChevronDown, LoaderCircle} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {providers} from './provider-options';
import {ApprovalHint} from './provider-approval-hint';

export type ImageConnection = {provider:string; base_url:string; model:string; has_key:boolean; configured:boolean};
type Connection = {provider:string; base_url:string; vision:ImageConnection};

export function VisionSetup({connection, admin, showApproval, changed}:{connection:Connection; admin:boolean; showApproval:(address:string)=>void; changed:(value:ImageConnection)=>void}) {
 const saved = connection.vision;
 const [choice,setChoice]=useState('__main__'), [custom,setCustom]=useState('custom'), [base,setBase]=useState(''),
  [key,setKey]=useState(''), [model,setModel]=useState(''), [models,setModels]=useState<{id:string;name:string}[]>([]),
  [busy,setBusy]=useState(''), [checking,setChecking]=useState(false), [cancelled,setCancelled]=useState(false),
  [error,setError]=useState(''), [message,setMessage]=useState('');
 // The image check on saving has no clock in the browser: the server ends it, or the person with "Abbrechen".
 const saveRequest=useRef<AbortController|null>(null), submit=useRef<HTMLButtonElement>(null), focusSubmit=useRef(false);
 useEffect(()=>{if(busy||!focusSubmit.current)return;focusSubmit.current=false;submit.current?.focus();},[busy]);
 useEffect(()=>()=>{const request=saveRequest.current;saveRequest.current=null;request?.abort();},[]);
 useEffect(()=>{
  setChoice(saved.configured ? providers.find(p=>p.id===saved.provider&&p.url===saved.base_url)?.id ?? 'custom' : '__main__');
  setCustom(saved.provider||'custom');setBase(saved.base_url);setModel(saved.model);setKey('');setModels([]);setError('');
 },[saved]);
 const useMain=choice==='__main__';
 const provider=useMain?connection.provider:choice==='custom'?custom:choice;
 const address=useMain?connection.base_url:base;
 const retained=saved.has_key&&provider===saved.provider&&address.replace(/\/$/,'')===saved.base_url.replace(/\/$/,'');
 const body={provider,base_url:address,api_key:key,model,use_main:useMain};
 function choose(value:string) {
  setChoice(value);setCustom('custom');setBase(providers.find(p=>p.id===value)?.url??'');setKey('');setModel('');setModels([]);setError('');setMessage('');
 }
 // The person ended the check. The server may have saved just before it saw that: show what is there, not what was meant.
 async function afterCancel() {
  setChecking(false);
  try {
   const now=(await api<{vision:ImageConnection}>('/provider')).vision;
   if((['provider','base_url','model','has_key','configured'] as const).every(k=>now[k]===saved[k])) return setCancelled(true);
   changed(now);setKey('');setMessage(tr('Bildprüfung bestanden. Der eigene Bildzugang ist gespeichert.'));
  } catch(e) {setError((e as Error).message);}
 }
 async function save(disable=false) {
  const request=new AbortController();saveRequest.current=request;
  setBusy(disable?'disable':'save');setChecking(!disable);setError('');setMessage('');setCancelled(false);
  try {
   const value=await api<ImageConnection>('/provider/vision',disable?{model:''}:body,'PUT',request.signal,{untimed:!disable});
   setChecking(false);
   changed(value);setKey('');setMessage(tr(disable?'Bildverständnis ausgeschaltet.':'Bildprüfung bestanden. Der eigene Bildzugang ist gespeichert.'));
  } catch(e) {
   if(!request.signal.aborted) setError((e as Error).message);
   else if(saveRequest.current===request) await afterCancel();
  } finally {setBusy('');setChecking(false);}
 }
 return <details className="connection-advanced">
  <summary><ChevronDown size={15}/>{tr('Bildverständnis')}<span>{saved.configured?saved.model:tr('Noch nicht eingerichtet')}</span></summary>
  <p>{tr('Fotos, Diagramme und gescannte Seiten verstehen. Wähle dafür einen eigenen Zugang und ein Bildmodell. Das Gesprächsmodell bleibt unverändert.')}</p>
  {saved.configured&&<p className="muted">{tr('Aktueller Bildzugang:')} {providers.find(p=>p.id===saved.provider)?.name??saved.provider} · {saved.base_url||tr('Standardadresse des Anbieters')}</p>}
  <form onSubmit={e=>{e.preventDefault();void save();}}>
   <fieldset disabled={Boolean(busy)} className="connection-fields"><legend className="sr-only">{tr('Bildzugang einrichten')}</legend>
    <div className="provider-fields">
     <label className="full">{tr('Anbieter für Bilder')}<select value={choice} onChange={e=>choose(e.target.value)}>
      <option value="__main__">{tr('Aktuellen Gesprächszugang übernehmen')}</option>
      {providers.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
      <option value="custom">{tr('Anderer Anbieter')}</option>
     </select></label>
     {useMain?<p className="muted full">{tr('Übernommen wird:')} {connection.provider} · {connection.base_url||tr('Standardadresse des Anbieters')}. {tr('Nach dem Speichern bleibt dieser Bildzugang unabhängig von späteren Änderungen am Gesprächszugang.')}</p>:<>
      {choice==='custom'&&<label>{tr('Anbieter-ID')}<input required value={custom} pattern="[a-zA-Z0-9_-]{1,80}" onChange={e=>{setCustom(e.target.value);setKey('');setModels([]);}}/></label>}
      <label>{tr('API-Schlüssel für Bilder')}<input type="password" autoComplete="off" spellCheck={false} value={key} placeholder={retained?tr('Gespeicherten Schlüssel behalten'):tr('API-Schlüssel einfügen')} onChange={e=>{setKey(e.target.value);setModels([]);}}/>
       <small>{retained?tr('Leer lassen, um den gespeicherten Bildzugang zu behalten.'):tr('Es wird kein Schlüssel einer anderen Verbindung übernommen.')}</small></label>
      {(choice==='custom'||choice==='ollama')&&<label>{tr('API-Adresse für Bilder')}<input type="url" required value={base} onChange={e=>{setBase(e.target.value);setKey('');setModels([]);}} placeholder={tr("https://dein-anbieter.example/v1")}/></label>}
     </>}
     <label className="full">{tr('Bildmodell')}<input required list="vision-models" value={model} onChange={e=>setModel(e.target.value)} placeholder={tr('Modell-ID auswählen oder eingeben')}/>
      <datalist id="vision-models">{models.map(m=><option key={m.id} value={m.id}>{m.name}</option>)}</datalist></label>
    </div>
    <div className="inline-actions">
     <button type="button" onClick={async()=>{setBusy('models');setError('');setMessage('');try{setModels(await api('/provider/vision/models',body,'POST'));}catch(e){setError((e as Error).message);}finally{setBusy('');}}}>{tr(busy==='models'?'Modelle werden geladen …':'Modelle laden')}</button>
     <button ref={submit} className="primary" type="submit" disabled={!model.trim()}>{busy==='save'&&<LoaderCircle className="spin" size={16}/>} {tr(busy==='save'?'Bildmodell wird geprüft …':'Bildmodell prüfen und speichern')}</button>
     {saved.configured&&<button type="button" onClick={()=>void save(true)}>{tr('Bildverständnis ausschalten')}</button>}
    </div>
   </fieldset>
   {checking&&<div className="connection-submit">
    <p role="status">{tr('Bildmodell und Testbild werden geprüft. Bei einem langsamen Modell kann das länger dauern; mit „Abbrechen“ brichst du ab.')}</p>
    <button type="button" className="secondary" onClick={()=>{focusSubmit.current=true;saveRequest.current?.abort();}}>{tr('Abbrechen')}</button>
   </div>}
  </form>
  <p className="muted">{tr('Die Prüfung sendet nur ein künstliches Testbild an den gewählten Bildanbieter. Deine Dateien werden erst bei einer entsprechenden Bildanalyse übertragen. Die lokale Texterkennung funktioniert auch ohne Bildmodell.')}</p>
  {error&&<p className="error" role="alert">{error}</p>}<ApprovalHint error={error} admin={admin} showApproval={()=>showApproval(address)}/>{message&&<p role="status">{message}</p>}{cancelled&&<p role="status">{tr('Abgebrochen.')}</p>}
 </details>;
}
