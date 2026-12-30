import { useEffect, useRef, useState } from "react";
import { Bell, BookOpen, Check, FileText, Plus, RefreshCw, Sparkles, Trash2 } from 'lucide-react';
import { api } from "./api";
import { tr } from "./i18n";
import { AccountRead } from "./account-read";
import { ServiceConnect, type Connected } from "./service-setup";

export type SavedMailSearch={name:string;account_id:string;filters:Record<string,string|boolean|null>};
export type InboxPreferencesValue = {shortcuts?:boolean;auto_next?:boolean;saved_searches?:SavedMailSearch[]; recipient_groups?:{name:string;emails:string[]}[];templates?:{name:string;body:string}[];revision: number; notify_mail: boolean; mail_notice_mode?: "all"|"relevant"; notify_calendar: boolean; notify_followup: boolean; auto_analyze: boolean; load_images: boolean; poll_minutes: number; week_start: "monday" | "sunday"; default_account: string | null; contact_service_id?: string | null };
type Connection={id:string;title:string;enabled:boolean;program?:unknown;credential_source?:string};
type Section='reading'|'notices'|'lumen'|'library';
const sections:[Section,string,typeof Bell][]=[['reading','Lesen & Schreiben',BookOpen],['notices','Mitteilungen',Bell],['lumen','Lumen',Sparkles],['library','Vorlagen & Suchen',FileText]];
const names:Record<string,string>={shortcuts:'Tastenkürzel',auto_next:'Weiterblättern',saved_searches:'Gespeicherte Suchen',templates:'Textvorlagen',notify_mail:'Neue Nachrichten',mail_notice_mode:'Auswahl der Mailhinweise',notify_calendar:'Terminerinnerungen',notify_followup:'Zurückgestellte Nachrichten',auto_analyze:'Automatische Lumen-Prüfung',load_images:'Externe Bilder',poll_minutes:'Post abrufen',week_start:'Wochenbeginn',default_account:'Standardkonto',contact_service_id:'Google-Kontakte beim Schreiben'};

export function InboxPreferences({accounts,onDirty,assist}:{accounts:{id:string;title:string;address:string;service_id?:string|null}[];onDirty:(dirty:boolean)=>void;assist?:(prompt:string)=>void}) {
 const [value,setValue]=useState<InboxPreferencesValue|null>(null),[saved,setSaved]=useState(''),[section,setSection]=useState<Section>('reading');
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('');
 const [connections,setConnections]=useState<Connection[]|null>(null);
 const loadConnections=(signal?:AbortSignal)=>api<Connection[]>('/services/mcp',undefined,undefined,signal).then(all=>{if(!signal?.aborted)setConnections(all.filter(v=>v.enabled&&!v.program&&v.credential_source!=='vault'));}).catch(()=>{});
 useEffect(()=>{const c=new AbortController();void loadConnections(c.signal);return()=>c.abort();},[]);
 const alive=useRef(true),pending=useRef(false),controller=useRef<AbortController|null>(null),panel=useRef<HTMLFieldSetElement>(null);
 const changes=value&&saved?Object.keys(value).filter(k=>k!=='revision'&&JSON.stringify(value[k as keyof InboxPreferencesValue])!==JSON.stringify(JSON.parse(saved)[k])):[];
 const dirty=changes.length>0;
 async function load(){
  if(pending.current||dirty&&!confirm(tr('Ungespeicherte Änderungen verwerfen und die aktuellen Einstellungen laden?')))return;
  controller.current?.abort();const c=new AbortController();controller.current=c;setBusy(true);setError('');
  try{const v=await api<InboxPreferencesValue>('/inbox/preferences',undefined,undefined,c.signal);if(c.signal.aborted)return;const initial={...v};setValue(initial);setSaved(JSON.stringify(initial));setNotice('');}
  catch(e){if(!c.signal.aborted)setError((e as Error).message);}finally{if(!c.signal.aborted&&alive.current)setBusy(false);}
 }
 useEffect(()=>{alive.current=true;void load();return()=>{alive.current=false;controller.current?.abort();};},[]);
 useEffect(()=>{onDirty(dirty||pending.current);return()=>onDirty(false);},[dirty,busy,onDirty]);
 function change(values:Partial<InboxPreferencesValue>){setValue(v=>v?{...v,...values}:v);setNotice('');}
 function problem(tab:Section,message:string){setSection(tab);setError(tr(message));requestAnimationFrame(()=>panel.current?.querySelector<HTMLInputElement>(':invalid')?.focus());}
 async function save(){
  if(!value||pending.current||!dirty)return;
  if(value.templates?.some(v=>!v.name.trim()||!v.body.trim())){problem('library','Jede Textvorlage braucht einen Namen und einen Text.');return;}
  pending.current=true;setBusy(true);setError('');setNotice('');
  try{const fresh=await api<InboxPreferencesValue>('/inbox/preferences',value,'PUT');if(alive.current){setValue(fresh);setSaved(JSON.stringify(fresh));setNotice(tr('Einstellungen gespeichert.'));}}
  catch(e){if(alive.current)setError((e as Error).message);}finally{pending.current=false;if(alive.current)setBusy(false);}
 }
 // A contacts connection made here is saved at once; other unsaved changes stay as they are.
 async function takeContacts(connection:Connected){
  const fresh=await api<InboxPreferencesValue>('/inbox/preferences',{...JSON.parse(saved),contact_service_id:connection.id},'PUT');
  await loadConnections();
  setSaved(JSON.stringify(fresh));setValue(v=>v&&{...v,revision:fresh.revision,contact_service_id:fresh.contact_service_id});
  setNotice('');
 }
 function toggle(key:'notify_mail'|'notify_calendar'|'notify_followup'|'auto_analyze'|'load_images'|'shortcuts'|'auto_next',title:string,description:string){
  return <label className="li-preference-row"><span><strong>{tr(title)}</strong><small id={'inbox-setting-'+key}>{tr(description)}</small></span><input type="checkbox" role="switch" aria-label={tr(title)} aria-describedby={'inbox-setting-'+key} checked={!!value![key]} onChange={e=>change({[key]:e.target.checked})}/></label>;
 }
 function help(prompt:string){assist?.(tr(prompt)+' '+tr('Erkläre die passenden vorhandenen Inbox-Einstellungen kurz und verständlich. Beziehe dich auf meine gespeicherten Einstellungen. Mache nur Vorschläge; ändere keine Einstellungen und lies keine Mails.'));}
 return <section className="li-preferences" aria-label={tr('Inbox-Einstellungen')}>
  <div className="li-pagehead"><div><h2>{tr('Einstellungen')}</h2><p>{tr('Deine Post, dein Rhythmus.')}</p></div><div className="inline-actions"><button disabled={busy} onClick={()=>void load()}><RefreshCw size={16}/>{tr('Neu laden')}</button>{assist&&<button disabled={busy||dirty||!value} onClick={()=>help('Hilf mir, meine Inbox passend einzustellen.')}><Sparkles size={16}/>{tr('Mit Lumen abstimmen')}</button>}</div></div>
  <nav className="li-preference-tabs" aria-label={tr('Einstellungsbereiche')}>{sections.map(([id,title,Icon])=><button type="button" key={id} aria-pressed={section===id} disabled={busy} onClick={()=>setSection(id)}><Icon size={16}/>{tr(title)}</button>)}</nav>
  {error&&<div className="error" role="alert"><p>{error}</p><button disabled={busy} onClick={()=>void load()}>{tr('Aktuelle Einstellungen laden')}</button></div>}
  {!value?<p role="status">{tr(busy?'Einstellungen werden geladen …':'Einstellungen konnten nicht geladen werden.')}</p>:<form className="li-settings" onSubmit={e=>{e.preventDefault();void save();}}>
   <fieldset disabled={busy} ref={panel}>
    {section==='reading'&&<>
     <div className="li-preference-heading"><h3>{tr('Lesen & Schreiben')}</h3><p>{tr('So arbeitet Inbox, wenn du deine Post öffnest.')}</p></div>
     {toggle('load_images','Bilder automatisch laden','Externe Bilder werden beim Öffnen geladen. Der Absender kann dadurch erkennen, dass du die Mail geöffnet hast.')}
     {toggle('shortcuts','Mit Tastenkürzeln arbeiten','J / K: nächste oder vorherige Mail. R: antworten. E: archivieren. Während du schreibst, bleiben diese Mailaktionen aus.')}
     {toggle('auto_next','Nach dem Aufräumen weiterblättern','Nach Archivieren oder Verschieben in den Papierkorb öffnet sich die nächste Mail.')}
     <div className="li-preference-fields"><label>{tr('Standardkonto für neue Mails')}<select aria-label={tr('Standardkonto für neue Mails')} value={value.default_account||''} onChange={e=>change({default_account:e.target.value||null})}><option value="">{tr('Erstes verbundenes Konto')}</option>{value.default_account&&!accounts.some(a=>a.id===value.default_account)&&<option value={value.default_account}>{tr('Nicht mehr verbundenes Konto')}</option>}{accounts.map(a=><option key={a.id} value={a.id}>{a.title} · {a.address}</option>)}</select><small>{tr('Beim Schreiben kannst du weiterhin ein anderes Konto wählen.')}</small></label>
      <label>{tr('Neue Post abrufen')}<select aria-label={tr('Neue Post abrufen')} value={value.poll_minutes} onChange={e=>change({poll_minutes:Number(e.target.value)})}><option value="0">{tr('Nur manuell')}</option><option value="5">{tr('Alle 5 Minuten')}</option><option value="15">{tr('Alle 15 Minuten')}</option></select><small>{tr('Gilt auch für die Prüfung neuer Mails auf Hinweise und nächste Schritte.')}</small></label>
      <label>{tr('Wochenbeginn im Kalender')}<select value={value.week_start} onChange={e=>change({week_start:e.target.value as 'monday'|'sunday'})}><option value="monday">{tr('Montag')}</option><option value="sunday">{tr('Sonntag')}</option></select></label>
      <label>{tr('Google-Kontakte beim Schreiben')}<select aria-label={tr('Google-Kontakte beim Schreiben')} value={value.contact_service_id||''} onChange={e=>change({contact_service_id:e.target.value||null})}><option value="">{tr('Nicht vorschlagen')}</option>{value.contact_service_id&&connections&&!connections.some(v=>v.id===value.contact_service_id)&&<option value={value.contact_service_id}>{tr('Nicht mehr verbundener Dienstzugang')}</option>}{(connections||[]).map(v=><option key={v.id} value={v.id}>{v.title}</option>)}</select><small>{tr('Ab drei Zeichen fragt Lumen beim Tippen dort nach. Von den Kontakten wird nichts gespeichert.')}</small></label>
     </div>
     {value.contact_service_id && value.contact_service_id===JSON.parse(saved).contact_service_id && <AccountRead store="contacts" id={value.contact_service_id} name={tr("Kontakte")}/>}
     {!connections?.some(v=>v.id===value.contact_service_id)&&<ServiceConnect app="contacts" onConnected={takeContacts}/>}
    </>}
    {section==='notices'&&<>
     <div className="li-preference-heading"><h3>{tr('Mitteilungen')}</h3><p>{tr('Wähle, wofür Lumen dich aufmerksam machen soll.')}</p></div>
     {toggle('notify_mail','Neue Nachrichten','Neue Post steht nach deiner Auswahl unter „Mitteilungen“.')}
     {value.notify_mail&&<label>{tr('Welche Mails melden?')}<select aria-label={tr('Welche Mails melden?')} value={value.mail_notice_mode||'all'} onChange={e=>change({mail_notice_mode:e.target.value as 'all'|'relevant'})}><option value="all">{tr('Alle neuen Mails')}</option><option value="relevant">{tr('Persönliche und wichtige Mails · mit Zusammenfassung')}</option></select><small>{tr('Lumen prüft neue Mailtexte mit deiner gewählten KI-Anbindung. Bei einem Cloud-Anbieter werden sie dorthin übertragen. Newsletter und Werbung bleiben still; deine Mails bleiben in Inbox erhalten.')}</small></label>}
     {toggle('notify_calendar','An Termine erinnern','Erinnerungen aus deinen Lumen-Kalendern.')}
     {toggle('notify_followup','Zurückgestellte Nachrichten','Mitteilung, wenn eine zurückgestellte Nachricht wieder fällig ist.')}
     <p className="muted">{tr('Ob sie zusätzlich als Push auf deinem Handy erscheinen, stellst du unter „Mitteilungen“ ein.')}</p>
     <p className="muted">{tr('In deiner Ruhezeit hält Lumen auch Inbox-Mitteilungen zurück. Du stellst sie unter Heute → Lumen bleibt dran ein.')}</p>
    </>}
    {section==='lumen'&&<>
     <div className="li-preference-heading"><h3>{tr('Lumen in deiner Inbox')}</h3><p>{tr('Du entscheidest, wann Lumen mitliest.')}</p></div>
     {toggle('auto_analyze','Neue Mails auf nächste Schritte prüfen','Lumen liest neu eintreffende Mails mit deiner eingerichteten KI-Anbindung und bereitet Vorschläge vor. Eine Cloud-Anbindung überträgt dafür Mailtext an den gewählten Anbieter. Lumen sendet dabei nichts und führt keine Werkzeuge aus.')}
     {value.auto_analyze&&value.poll_minutes===0&&<p className="li-notice" role="status">{tr('Der automatische Abruf ist aus. Wähle unter Lesen & Schreiben ein Abrufintervall, damit Lumen neue Mails selbstständig prüfen kann.')}</p>}
     <p>{tr('Auch ohne automatische Prüfung kannst du jede Mail mit „Mit Lumen“ besprechen. Versand und Übernahmen bleiben deine Entscheidung.')}</p>
     {assist&&<div className="inline-actions"><button type="button" disabled={dirty} onClick={()=>help('Welche meiner Einstellungen helfen mir, weniger unterbrochen zu werden?')}>{tr('Weniger Unterbrechungen')}</button><button type="button" disabled={dirty} onClick={()=>help('Welche Daten gehen bei der automatischen Mailprüfung an meine KI-Anbindung?')}>{tr('Datenschutz erklären')}</button></div>}
     {dirty&&<p className="muted">{tr('Speichere deine Änderungen, bevor du die Einstellungen mit Lumen besprichst.')}</p>}
    </>}
    {section==='library'&&<>
     <div className="li-preference-heading"><h3>{tr('Textvorlagen')}</h3><p>{tr('Wiederkehrende Texte beim Schreiben einfügen. Signaturen findest du beim jeweiligen Mailkonto.')}</p></div>
     {!value.templates?.length&&<p className="li-empty">{tr('Noch keine Textvorlagen. Lege zum Beispiel eine kurze Rückfrage oder eine Grußformel an.')}</p>}
     {(value.templates||[]).map((item,index)=><div className="li-preference-template" key={index}><label>{tr('Name')}<input required maxLength={100} value={item.name} onChange={e=>change({templates:value.templates!.map((v,i)=>i===index?{...v,name:e.target.value}:v)})}/></label><label>{tr('Text')}<textarea required maxLength={6000} rows={4} value={item.body} onChange={e=>change({templates:value.templates!.map((v,i)=>i===index?{...v,body:e.target.value}:v)})}/></label><button type="button" onClick={()=>change({templates:value.templates!.filter((_,i)=>i!==index)})}><Trash2 size={16}/>{tr('Vorlage entfernen')}</button></div>)}
     <button type="button" disabled={(value.templates||[]).length>=30} onClick={()=>change({templates:[...(value.templates||[]),{name:'',body:''}]})}><Plus size={16}/>{tr('Vorlage hinzufügen')}</button>
     <div className="li-form-section"><h3>{tr('Gespeicherte Suchen')}</h3><p>{tr('Suchen legst du direkt in der Postansicht an. Hier kannst du sie entfernen.')}</p>
      {!value.saved_searches?.length&&<p className="muted">{tr('Noch keine gespeicherten Suchen.')}</p>}
      {(value.saved_searches||[]).map((search,index)=><div className="li-row" key={index}><div><strong>{search.name}</strong><p>{accounts.find(a=>a.id===search.account_id)?.title||tr('Nicht mehr verbundenes Konto')}{search.filters.query?' · '+search.filters.query:''}</p></div><button type="button" onClick={()=>change({saved_searches:value.saved_searches!.filter((_,i)=>i!==index)})}><Trash2 size={16}/>{tr('Suche entfernen')}</button></div>)}
     </div>
    </>}
   </fieldset>
   <footer className="li-preference-save"><div aria-live="polite">{notice||tr(dirty?'Ungespeicherte Änderungen':value.revision?'Alles gespeichert':'Standardeinstellungen')}{dirty&&<details><summary>{changes.length} {tr(changes.length===1?'Änderung ansehen':'Änderungen ansehen')}</summary><ul>{changes.map(k=><li key={k}>{tr(names[k]||k)}</li>)}</ul></details>}</div><div className="inline-actions"><button type="button" disabled={busy||!dirty} onClick={()=>{setValue(JSON.parse(saved));setNotice('');setError('');}}>{tr('Verwerfen')}</button><button type="submit" className="primary" disabled={busy||!dirty}><Check size={16}/>{tr(busy?'Speichert …':'Speichern')}</button></div></footer>
  </form>}
 </section>;
}
