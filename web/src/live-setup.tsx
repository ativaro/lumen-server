import {useEffect, useState} from 'react';
import {ChevronDown} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {AddressApproval, ProviderKeyHint, notApproved} from './provider-approval-hint';
import {originOf, providers} from './provider-options';

export type LiveConnection = {provider:string; base_url:string; model:string; has_key:boolean; configured:boolean; consent:boolean; address_approved?:boolean};

const openai = providers.find(provider => provider.id === 'openai')!;
/** The models whose price per minute OpenAI lists (developers.openai.com/api/docs/pricing, read 01.01.2027). */
export const priced = ['gpt-live-1.2', 'gpt-live-1.1'];

/** The voice for talking live: a connection beside the conversation's own. The voice only hears and speaks; each
 * request becomes an ordinary task. */
export function LiveSetup({connection, admin, approve, changed}:{connection:{provider:string; base_url:string; live:LiveConnection}; admin:boolean; approve:(origin:string,plaintext:boolean)=>Promise<string>; changed:(value:LiveConnection)=>void}) {
 const saved = connection.live;
 const [choice,setChoice]=useState('openai'), [base,setBase]=useState(''), [model,setModel]=useState(''), [key,setKey]=useState(''),
  [busy,setBusy]=useState(false), [error,setError]=useState(''), [message,setMessage]=useState('');
 // The conversation's access is offered only where the voice can use it: OpenAI, or an own address.
 const usable = connection.base_url ? !connection.base_url.startsWith('desktop://') : connection.provider === 'openai';
 useEffect(()=>{
  setChoice(saved.configured ? saved.base_url ? 'own' : 'openai' : usable ? 'main' : 'openai');
  setBase(saved.base_url);setModel(saved.model.slice(saved.model.indexOf('/')+1));setKey('');setError('');
 },[saved.configured,saved.provider,saved.base_url,saved.model]);
 const provider = choice === 'own' ? (saved.base_url ? saved.provider : 'custom') : 'openai';
 const own = choice === 'own' ? base : choice === 'main' ? connection.base_url : '';
 const address = choice === 'own' ? base : '';
 const retained = saved.has_key && provider === saved.provider && address.replace(/\/$/,'') === saved.base_url.replace(/\/$/,'');
 // Who receives the sound: the saved connection, before that the one the form would save.
 const at = saved.configured ? saved.base_url : own;
 const recipient = at || !saved.configured && choice === 'own' ? originOf(at) || tr('die eingetragene Adresse') : openai.name;
 async function send(path:string, body:unknown, done:string) {
  setBusy(true);setError('');setMessage('');
  try { changed(await api<LiveConnection>(path, body, 'PUT'));setKey('');setMessage(done); }
  catch(e) { setError((e as Error).message); }
  finally { setBusy(false); }
 }
 const save = () => send('/provider/live', choice === 'main' ? {use_main:true, model} : {provider, base_url:address, api_key:key, model}, tr('Live reden ist gespeichert.'));
 const allow = (agree:boolean) => send('/live/consent', {agree, provider:saved.provider, base_url:saved.base_url}, agree ? tr('Live reden ist erlaubt.') : tr('Die Erlaubnis ist zurückgenommen.'));
 return <details className="connection-advanced">
  <summary><ChevronDown size={15}/>{tr('Live reden')}<span>{!saved.configured ? tr('Noch nicht eingerichtet') : saved.consent ? saved.model : tr('Noch nicht erlaubt')}</span></summary>
  <p>{tr('Sprich mit Lumen und hör die Antwort. Ein Sprachmodell hört zu und liest vor; jede Bitte wird ein gewöhnlicher Auftrag wie beim Tippen.')}</p>
  <form onSubmit={event=>{event.preventDefault();void save();}}>
   <fieldset disabled={busy} className="connection-fields"><legend className="sr-only">{tr('Live reden einrichten')}</legend>
    <div className="provider-fields">
     <label className="full">{tr('Anbieter der Stimme')}<select value={choice} onChange={e=>{setChoice(e.target.value);setKey('');setError('');}}>
      {usable && <option value="main">{tr('Aktuellen Gesprächszugang übernehmen')}</option>}
      <option value="openai">{openai.name}</option>
      <option value="own">{tr('Eigene Adresse wie OpenAI')}</option>
     </select></label>
     {choice==='main' ? <p className="muted full">{tr('Nach dem Speichern bleibt dieser Zugang unabhängig von späteren Änderungen am Gesprächszugang.')}</p> : <>
      {choice==='own' && <label>{tr('API-Adresse der Stimme')}<input type="url" required value={base} onChange={e=>{setBase(e.target.value);setKey('');setError('');}} placeholder={tr('https://dein-anbieter.example/v1')}/></label>}
      <label>{tr('API-Schlüssel der Stimme')}<input type="password" autoComplete="off" spellCheck={false} value={key} placeholder={retained ? tr('Gespeicherten Schlüssel behalten') : tr('API-Schlüssel einfügen')} onChange={e=>setKey(e.target.value)}/></label>
      {choice==='openai' && <ProviderKeyHint choice="openai" address={openai.url}/>}
     </>}
     <label className="full">{tr('Sprachmodell')}<input required value={model} onChange={e=>setModel(e.target.value)} placeholder={priced[0]}/></label>
    </div>
    <p>{tr('Beim Live reden gehen dein Ton, die vorgelesenen Antworten und die letzten Beiträge des geöffneten Gesprächs an {0}, auch was Lumen darin aus Mails oder dem Web gelesen hat. Lumen speichert den Ton nicht und bittet den Anbieter, die Sitzung nicht zu speichern.').replace('{0}',()=>recipient)}</p>
    <p className="muted">{choice!=='own' && !own && priced.includes(model.trim())
     ? tr('Preis laut Liste von OpenAI am 01.01.2027: etwa 0,05 US-Dollar je Minute, im Ruhezustand 0,02. Die Aufträge kosten wie beim Tippen.')
     : tr('Was eine Minute kostet, steht beim Anbieter. Die Aufträge kosten wie beim Tippen.')}</p>
    <div className="inline-actions">
     <button className="primary" type="submit" disabled={!model.trim()}>{tr('Speichern')}</button>
     {saved.configured && <button type="button" onClick={()=>void allow(!saved.consent)}>{saved.consent ? tr('Erlaubnis zurücknehmen') : tr('Erlauben')}</button>}
     {saved.configured && <button type="button" onClick={()=>void send('/provider/live', {model:''}, tr('Live reden ist ausgeschaltet.'))}>{tr('Live reden ausschalten')}</button>}
    </div>
   </fieldset>
  </form>
  {error && <p className="error" role="alert">{error}</p>}
  {error===notApproved() && <AddressApproval address={address || connection.base_url} admin={admin} busy={busy} approve={approve} noLoad/>}
  {message && <p role="status">{message}</p>}
 </details>;
}
