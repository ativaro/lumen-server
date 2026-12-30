import {useEffect, useRef, useState} from 'react';
import {ChevronDown, LoaderCircle} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {providers, choiceOf, localAddress, isAddress, originOf} from './provider-options';
import {ProviderKeyHint, AddressApproval, notApproved} from './provider-approval-hint';
import {ModelPlace, OwnModelNotes, computerAddress, shownAddress, type Computer, type OwnModel} from './own-model';
import {engineReady} from './engine-program';

export type ImageConnection = {provider:string; base_url:string; model:string; has_key:boolean; configured:boolean; address_approved?:boolean; own_model?:OwnModel};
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
  sends:tr('Lumen kann mehrere kurze Testanfragen ohne deine Inhalte senden.'),
  saved:tr('Ersatzmodell gespeichert.'), removed:tr('Ersatzmodell entfernt.'),
};

/** `offered`: the addresses offered to allow higher up, which this form does not offer a second time; `offers`:
 * told the one this form offers, while it is open; `origins`: what the administration has allowed, as this page knows it. */
export function BesideSetup({part, computers, connection, suggestions=[], admin, approve, offered, offers, origins, changed}:{part:'vision'|'fallback'; computers:Computer[]; connection:Connection; suggestions?:{id:string;name:string}[]; admin:boolean; approve:(origin:string,plaintext:boolean)=>Promise<string>; offered:string[]; offers?:(address:string)=>void; origins:{origin:string}[]; changed:(value:ImageConnection)=>void}) {
 const saved = connection[part], text = words(part);
 const [choice,setChoice]=useState('__main__'), [custom,setCustom]=useState('custom'), [base,setBase]=useState(''),
  [key,setKey]=useState(''), [model,setModel]=useState(''), [models,setModels]=useState<{id:string;name:string}[]>([]),
  [busy,setBusy]=useState(''), [checking,setChecking]=useState(false), [cancelled,setCancelled]=useState(false),
  [error,setError]=useState(''), [message,setMessage]=useState(''), [badAddress,setBadAddress]=useState(false), [toModel,setToModel]=useState(false),
  [shown,setShown]=useState(false), [engine,setEngine]=useState('');
 const modelInput=useRef<HTMLInputElement>(null);
 useEffect(()=>{if(busy||!toModel)return;setToModel(false);modelInput.current?.focus();},[busy,toModel]);
 // The image check on saving has no clock in the browser: the server ends it, or the person with "Abbrechen".
 const saveRequest=useRef<AbortController|null>(null), submit=useRef<HTMLButtonElement>(null), focusSubmit=useRef(false);
 useEffect(()=>{if(busy||!focusSubmit.current)return;focusSubmit.current=false;submit.current?.focus();},[busy]);
 useEffect(()=>()=>{const request=saveRequest.current;saveRequest.current=null;request?.abort();},[]);
 useEffect(()=>{
  setChoice(saved.configured ? choiceOf(saved) : '__main__');
  setCustom(saved.provider||'custom');setBase(saved.base_url);setModel(saved.model);setKey('');setModels([]);setError('');
 },[saved]);
 const useMain=choice==='__main__';
 const provider=useMain?connection.provider:choice==='custom'?custom:choice;
 const address=useMain?connection.base_url:base;
 const local=choice==='local';
 const computer=local&&computerAddress(address);
 const retained=saved.has_key&&provider===saved.provider&&address.replace(/\/$/,'')===saved.base_url.replace(/\/$/,'');
 const body={provider,base_url:address,api_key:key,model,use_main:useMain};
 // The form is locked while the image check runs, and while the list waits for the download: both can be ended.
 const waiting=checking||busy==='models'&&Boolean(engine);
 // A local address as she wrote it, in full and shown so; `null`: what she wrote is no address, which is not sent.
 function full() {
  if(computer) return body;
  const written=local?localAddress(address):address;
  if(written!==address) setBase(written);
  const bad=local&&Boolean(written)&&!isAddress(written);
  setBadAddress(bad);
  return bad?null:{...body,base_url:written};
 }
 async function load() {
  const asked=full();if(!asked)return;
  const request=saveRequest.current=new AbortController();
  setBusy('models');setError('');setMessage('');
  try{
   // An address of its own lists its models without the engine.
   if(!asked.base_url)await engineReady(setEngine,request.signal);
   setModels(await api('/provider/'+part+'/models',asked,'POST',request.signal));
  }catch(e){if(!request.signal.aborted)setError((e as Error).message);}finally{setBusy('');}
 }
 // Allowed where the refusal stands: the models load by themselves.
 async function approveHere(origin:string,plaintext:boolean) {
  const refused=await approve(origin,plaintext);
  if(!refused){setToModel(true);await load();}
  return refused;
 }
 // Allowed meanwhile, above or under "Erweitert": what was refused here no longer stands.
 useEffect(()=>{if(origins.some(row=>originOf(row.origin)===originOf(address)))setError(now=>now===notApproved()?'':now);},[origins]);
 const approval=error===notApproved()&&!offered.some(other=>originOf(other)===originOf(address))&&<AddressApproval address={address} admin={admin} busy={Boolean(busy)} approve={approveHere}/>;
 // The saved address is withdrawn, or its computer no longer paired (`shownAddress` says that one): it does not look set
 // up. Where the form's own refusal says it already, that is the one place.
 const blocked=saved.configured&&saved.address_approved===false, lost=blocked&&computerAddress(saved.base_url), told=blocked&&!lost&&error!==notApproved();
 const allowable=told&&!offered.some(other=>originOf(other)===originOf(saved.base_url));
 const offering=shown?approval?address:allowable?saved.base_url:'':'';
 useEffect(()=>offers?.(offering),[offering]);
 function choose(value:string) {
  setBadAddress(false);setChoice(value);setCustom('custom');setKey('');setModel('');setModels([]);setError('');setMessage('');
  // A computer of hers that offers its model is the first choice.
  const hers=computers.find(one=>one.reachable);
  setBase(value==='local'&&hers?`desktop://${hers.device}`:providers.find(p=>p.id===value)?.url??'');
 }
 function place(value:string) {
  setBadAddress(false);setBase(value);setKey('');setModel('');setModels([]);setError('');setMessage('');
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
  const asked=disable?{model:''}:full();if(!asked)return;
  const request=new AbortController();saveRequest.current=request;
  setBusy(disable?'disable':'save');setChecking(!disable);setError('');setMessage('');setCancelled(false);
  try {
   if(!disable) await engineReady(setEngine,request.signal);
   const value=await api<ImageConnection>('/provider/'+part,asked,'PUT',request.signal,{untimed:!disable});
   setChecking(false);
   changed(value);setKey('');setMessage(disable?text.removed:text.saved);
  } catch(e) {
   if(!request.signal.aborted) setError((e as Error).message);
   else if(saveRequest.current===request) await afterCancel();
  } finally {setBusy('');setChecking(false);}
 }
 return <details className="connection-advanced" onToggle={e=>setShown(e.currentTarget.open)}>
  <summary><ChevronDown size={15}/>{text.title}<span>{!saved.configured?text.none:lost?tr('Rechner nicht verbunden'):blocked?tr('Adresse nicht freigegeben'):saved.model}</span></summary>
  <p>{text.intro}</p>
  {saved.configured&&<p className="muted">{text.current} {tr(providers.find(p=>p.id===saved.provider)?.name)||saved.provider} · {shownAddress(saved.base_url,computers)||tr('Standardadresse des Anbieters')}</p>}
  {told&&<p role="status">{notApproved()}</p>}
  {allowable&&<AddressApproval address={saved.base_url} admin={admin} busy={Boolean(busy)} approve={approve} noLoad/>}
  <form onSubmit={e=>{e.preventDefault();void save();}}>
   <fieldset disabled={Boolean(busy)} className="connection-fields"><legend className="sr-only">{text.legend}</legend>
    <div className="provider-fields">
     <label className="full">{text.provider}<select value={choice} onChange={e=>choose(e.target.value)}>
      <option value="__main__">{tr('Aktuellen Gesprächszugang übernehmen')}</option>
      {providers.map(p=><option key={p.id} value={p.id}>{tr(p.name)}</option>)}
      <option value="custom">{tr('Anderer Anbieter')}</option>
     </select></label>
     {useMain?<p className="muted full">{tr('Übernommen wird:')} {connection.provider} · {shownAddress(connection.base_url,computers)||tr('Standardadresse des Anbieters')}. {text.stays}</p>:<>
      {choice==='custom'&&<label>{tr('Anbieter-ID')}<input required value={custom} pattern="(?:[a-zA-Z0-9_]|-){1,80}" onChange={e=>{setCustom(e.target.value);setKey('');setModels([]);}}/></label>}
      {local&&<ModelPlace computers={computers} address={address} choose={place}/>}
      {local&&!computer&&<div className="full"><label>{text.address}<input type="text" inputMode="url" autoCapitalize="none" spellCheck={false} required value={base} aria-describedby={part+'-address-state'} aria-invalid={badAddress||undefined} onChange={e=>{setBase(e.target.value);setKey('');setModels([]);setError('');setBadAddress(false);}} onBlur={()=>{full();}} placeholder={tr('zum Beispiel 192.168.1.20')}/></label>
       <div id={part+'-address-state'} className="local-address-state" aria-live="polite">
        {badAddress&&<p>{tr('Das sieht nicht wie eine Adresse aus. Beispiel: 192.168.1.20 oder 192.168.1.20:1234.')}</p>}
        {approval}
       </div></div>}
      {!computer&&<label>{local?tr('API-Schlüssel · optional'):text.key}<input type="password" autoComplete="off" spellCheck={false} value={key} placeholder={retained?tr('Gespeicherten Schlüssel behalten'):local?tr('Nur falls dein Programm einen verlangt'):tr('API-Schlüssel einfügen')} onChange={e=>{setKey(e.target.value);setModels([]);}}/>
       <small>{retained?text.keep:tr('Es wird kein Schlüssel einer anderen Verbindung übernommen.')}</small></label>}
      <ProviderKeyHint choice={choice} address={address}/>
      {(choice==='custom'||choice==='ollama')&&<label>{text.address}<input type="url" required value={base} onChange={e=>{setBase(e.target.value);setKey('');setModels([]);setError('');}} placeholder={tr("https://dein-anbieter.example/v1")}/></label>}
     </>}
     <label className="full">{text.model}<input ref={modelInput} required list={part+'-models'} value={model} onChange={e=>setModel(e.target.value)} placeholder={tr('Modell-ID auswählen oder eingeben')}/>
      <datalist id={part+'-models'}>{(models.length||!useMain?models:suggestions).map(m=><option key={m.id} value={m.id}>{m.name}</option>)}</datalist></label>
    </div>
    <div className="inline-actions">
     <button type="button" onClick={()=>void load()}>{tr(busy==='models'?'Modelle werden geladen …':'Modelle laden')}</button>
     <button ref={submit} className="primary" type="submit" disabled={!model.trim()}>{busy==='save'&&<LoaderCircle className="spin" size={16}/>} {busy==='save'?text.saving:text.save}</button>
     {saved.configured&&<button type="button" onClick={()=>void save(true)}>{text.off}</button>}
    </div>
   </fieldset>
   {waiting&&<div className="connection-submit">
    <p role="status">{engine||(local?tr('Das Modell wird gerade geladen; beim ersten Mal kann das einige Minuten dauern. Mit „Abbrechen“ brichst du ab.'):text.checking)}</p>
    <button type="button" className="secondary" onClick={()=>{focusSubmit.current=true;saveRequest.current?.abort();}}>{tr('Abbrechen')}</button>
   </div>}
  </form>
  <p className="muted">{text.sends}{part==='fallback'&&!local&&' '+tr('Es gelten die Kosten deines Anbieters.')}</p>
  {error&&<p className="error" role="alert">{error}</p>}{!local&&approval}{message&&<p role="status">{message}</p>}{cancelled&&<p role="status">{tr('Abgebrochen.')}</p>}
  {/* The image model does no tasks: what a run needs of a window says nothing about it. */}
  {part==='fallback'&&saved.configured&&<OwnModelNotes own={saved.own_model} retest={tr('Klick danach auf „Ersatzmodell prüfen und speichern“.')}/>}
 </details>;
}
