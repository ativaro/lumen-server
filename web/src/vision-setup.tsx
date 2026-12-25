import {useEffect, useRef, useState} from 'react';
import {ChevronDown, LoaderCircle} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {providers} from './provider-options';
import {ApprovalHint} from './provider-approval-hint';

export type ImageConnection = {provider:string; base_url:string; model:string; has_key:boolean; configured:boolean};
type Connection = {provider:string; base_url:string; vision:ImageConnection; fallback:ImageConnection};

/** The words of the two connections a person may set up beside the conversation's own: for pictures, and as the
 * replacement model Lumen goes on with where the provider refuses. */
const words = (part:'vision'|'fallback') => part === 'vision' ? {
  title:tr('Bildverständnis'), none:tr('Noch nicht eingerichtet'),
  intro:tr('Fotos, Diagramme und gescannte Seiten verstehen. Wähle dafür einen eigenen Zugang und ein Bildmodell. Das Gesprächsmodell bleibt unverändert.'),
  current:tr('Aktueller Bildzugang:'), legend:tr('Bildzugang einrichten'), provider:tr('Anbieter für Bilder'), key:tr('API-Schlüssel für Bilder'),
  keep:tr('Leer lassen, um den gespeicherten Bildzugang zu behalten.'), address:tr('API-Adresse für Bilder'),
  stays:tr('Nach dem Speichern bleibt dieser Bildzugang unabhängig von späteren Änderungen am Gesprächszugang.'), model:tr('Bildmodell'),
  save:tr('Bildmodell prüfen und speichern'), saving:tr('Bildmodell wird geprüft …'), off:tr('Bildverständnis ausschalten'),
  checking:tr('Bildmodell und Testbild werden geprüft. Bei einem langsamen Modell kann das länger dauern; mit „Abbrechen“ brichst du ab.'),
  sends:tr('Die Prüfung sendet nur ein künstliches Testbild an den gewählten Bildanbieter. Deine Dateien werden erst bei einer entsprechenden Bildanalyse übertragen. Die lokale Texterkennung funktioniert auch ohne Bildmodell.'),
  saved:tr('Bildprüfung bestanden. Der eigene Bildzugang ist gespeichert.'), removed:tr('Bildverständnis ausgeschaltet.'),
} : {
  title:tr('Ersatzmodell'), none:tr('Kein Ersatz'),
  intro:tr('Nimmt dein Anbieter keine Anfragen an, ist er gestört oder dein Guthaben leer, macht Lumen mit diesem Modell weiter. Dann gehen die Inhalte des Auftrags an seinen Anbieter. Ohne Ersatz wartet Lumen wie bisher.'),
  current:tr('Aktueller Ersatz:'), legend:tr('Ersatzmodell einrichten'), provider:tr('Anbieter des Ersatzmodells'), key:tr('API-Schlüssel des Ersatzmodells'),
  keep:tr('Leer lassen, um den gespeicherten Schlüssel zu behalten.'), address:tr('API-Adresse des Ersatzmodells'),
  stays:tr('Nach dem Speichern bleibt dieser Ersatz unabhängig von späteren Änderungen am Gesprächszugang.'), model:tr('Ersatzmodell'),
  save:tr('Ersatzmodell prüfen und speichern'), saving:tr('Ersatzmodell wird geprüft …'), off:tr('Ersatz entfernen'),
  checking:tr('Das Ersatzmodell wird geprüft. Bei einem langsamen Modell kann das länger dauern; mit „Abbrechen“ brichst du ab.'),
  sends:tr('Eine kurze Testanfrage ohne deine Inhalte.') + ' ' + tr('Es gelten die Kosten deines Anbieters.'),
  saved:tr('Ersatzmodell gespeichert.'), removed:tr('Ersatzmodell entfernt.'),
};

export function BesideSetup({part, connection, suggestions=[], admin, showApproval, changed}:{part:'vision'|'fallback'; connection:Connection; suggestions?:{id:string;name:string}[]; admin:boolean; showApproval:(address:string)=>void; changed:(value:ImageConnection)=>void}) {
 const saved = connection[part], text = words(part);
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
   const now=(await api<Connection>('/provider'))[part];
   if((['provider','base_url','model','has_key','configured'] as const).every(k=>now[k]===saved[k])) return setCancelled(true);
   changed(now);setKey('');setMessage(text.saved);
  } catch(e) {setError((e as Error).message);}
 }
 async function save(disable=false) {
  const request=new AbortController();saveRequest.current=request;
  setBusy(disable?'disable':'save');setChecking(!disable);setError('');setMessage('');setCancelled(false);
  try {
   const value=await api<ImageConnection>('/provider/'+part,disable?{model:''}:body,'PUT',request.signal,{untimed:!disable});
   setChecking(false);
   changed(value);setKey('');setMessage(disable?text.removed:text.saved);
  } catch(e) {
   if(!request.signal.aborted) setError((e as Error).message);
   else if(saveRequest.current===request) await afterCancel();
  } finally {setBusy('');setChecking(false);}
 }
 return <details className="connection-advanced">
  <summary><ChevronDown size={15}/>{text.title}<span>{saved.configured?saved.model:text.none}</span></summary>
  <p>{text.intro}</p>
  {saved.configured&&<p className="muted">{text.current} {providers.find(p=>p.id===saved.provider)?.name??saved.provider} · {saved.base_url||tr('Standardadresse des Anbieters')}</p>}
  <form onSubmit={e=>{e.preventDefault();void save();}}>
   <fieldset disabled={Boolean(busy)} className="connection-fields"><legend className="sr-only">{text.legend}</legend>
    <div className="provider-fields">
     <label className="full">{text.provider}<select value={choice} onChange={e=>choose(e.target.value)}>
      <option value="__main__">{tr('Aktuellen Gesprächszugang übernehmen')}</option>
      {providers.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
      <option value="custom">{tr('Anderer Anbieter')}</option>
     </select></label>
     {useMain?<p className="muted full">{tr('Übernommen wird:')} {connection.provider} · {connection.base_url||tr('Standardadresse des Anbieters')}. {text.stays}</p>:<>
      {choice==='custom'&&<label>{tr('Anbieter-ID')}<input required value={custom} pattern="[a-zA-Z0-9_-]{1,80}" onChange={e=>{setCustom(e.target.value);setKey('');setModels([]);}}/></label>}
      <label>{text.key}<input type="password" autoComplete="off" spellCheck={false} value={key} placeholder={retained?tr('Gespeicherten Schlüssel behalten'):tr('API-Schlüssel einfügen')} onChange={e=>{setKey(e.target.value);setModels([]);}}/>
       <small>{retained?text.keep:tr('Es wird kein Schlüssel einer anderen Verbindung übernommen.')}</small></label>
      {(choice==='custom'||choice==='ollama')&&<label>{text.address}<input type="url" required value={base} onChange={e=>{setBase(e.target.value);setKey('');setModels([]);}} placeholder={tr("https://dein-anbieter.example/v1")}/></label>}
     </>}
     <label className="full">{text.model}<input required list={part+'-models'} value={model} onChange={e=>setModel(e.target.value)} placeholder={tr('Modell-ID auswählen oder eingeben')}/>
      <datalist id={part+'-models'}>{(models.length||!useMain?models:suggestions).map(m=><option key={m.id} value={m.id}>{m.name}</option>)}</datalist></label>
    </div>
    <div className="inline-actions">
     <button type="button" onClick={async()=>{setBusy('models');setError('');setMessage('');try{setModels(await api('/provider/'+part+'/models',body,'POST'));}catch(e){setError((e as Error).message);}finally{setBusy('');}}}>{tr(busy==='models'?'Modelle werden geladen …':'Modelle laden')}</button>
     <button ref={submit} className="primary" type="submit" disabled={!model.trim()}>{busy==='save'&&<LoaderCircle className="spin" size={16}/>} {busy==='save'?text.saving:text.save}</button>
     {saved.configured&&<button type="button" onClick={()=>void save(true)}>{text.off}</button>}
    </div>
   </fieldset>
   {checking&&<div className="connection-submit">
    <p role="status">{text.checking}</p>
    <button type="button" className="secondary" onClick={()=>{focusSubmit.current=true;saveRequest.current?.abort();}}>{tr('Abbrechen')}</button>
   </div>}
  </form>
  <p className="muted">{text.sends}</p>
  {error&&<p className="error" role="alert">{error}</p>}<ApprovalHint error={error} admin={admin} showApproval={()=>showApproval(address)}/>{message&&<p role="status">{message}</p>}{cancelled&&<p role="status">{tr('Abgebrochen.')}</p>}
 </details>;
}
