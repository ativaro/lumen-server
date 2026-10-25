import {useEffect,useRef,useState} from 'react';
import {api,type Task} from './api';
import {tr} from './i18n';
import type {Entry} from './code-library';
import {AppPreview,type PreviewControls} from './code-app-preview';
import {AppChecks,AppVersions} from './code-app-checks';
import {AppData} from './code-app-data';
import {ArrowRight,Monitor,Smartphone,Sparkles} from 'lucide-react';

type Value={title:string;description:string;html:string};
type Draft={revision:number;base_revision:number;value:Value;request:string;changes:string[]};
const valueOf=(e:Entry):Value=>({title:e.title,description:e.description,html:e.definition.html||''});
const equal=(a:unknown,b:unknown)=>JSON.stringify(a)===JSON.stringify(b);
const terminal=new Set(['completed','cancelled','failed','interrupted']);
function result(text:string){const v=JSON.parse(text);if(!v||Object.keys(v).sort().join()!=='changes,html'||typeof v.html!=='string'||!v.html.trim()||v.html.length>262144||!Array.isArray(v.changes)||!v.changes.length||v.changes.length>12||v.changes.some((c:unknown)=>typeof c!=='string'||!c.trim()||c.length>500))throw new Error(tr('Die KI hat keinen gültigen App-Entwurf geliefert.'));return v as {html:string;changes:string[]};}
export function AppEditor({entry,back,details,onDirty}:{entry:Entry;back:()=>void;details:()=>void;onDirty:(dirty:boolean)=>void}){
 const [saved,setSaved]=useState(entry),[draft,setDraft]=useState<Draft|null>(null),[mode,setMode]=useState('use'),[version,setVersion]=useState('draft'),[narrow,setNarrow]=useState(false),[reset,setReset]=useState(0),[review,setReview]=useState(false),[discarding,setDiscarding]=useState(false),[error,setError]=useState(''),[busy,setBusy]=useState(false),[task,setTask]=useState<Task|null>(null);
 const latest=useRef<Draft|null>(null),stored=useRef<Draft|null>(null),queue=useRef<Promise<unknown>>(Promise.resolve()),pending=useRef(false),alive=useRef(true),intent=useRef({signature:'',key:''}),ownTask=useRef(''),dialog=useRef<HTMLDialogElement>(null),discardDialog=useRef<HTMLDialogElement>(null),reviewed=useRef<Draft|null>(null);
 const previewControls=useRef<PreviewControls|null>(null);
 const base='/code-library/'+entry.id,working=!!task&&!terminal.has(task.state),dirty=!!draft&&!equal(draft.value,valueOf(saved));
 function loaded(d:Draft){latest.current=d;stored.current=d;setDraft(d);}
 useEffect(()=>{alive.current=true;const c=new AbortController();void api<Draft>(base+'/app-draft',undefined,undefined,c.signal).then(d=>{if(!c.signal.aborted){loaded(d);setMode(d.revision||!entry.definition.html?'edit':'use');if(!d.value.html&&!d.request&&entry.definition.prompt)change({request:entry.definition.prompt});}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>{alive.current=false;c.abort();};},[base]);
 function change(p:Partial<Draft>){if(!latest.current)return;const d={...latest.current,...p};latest.current=d;setDraft(d);}
 async function adopt(){if(!entry.last_task)return;const t=await api<Task>('/tasks/'+entry.last_task);if(t.state!=='completed')throw new Error(tr('Die App-Erstellung ist noch nicht erfolgreich abgeschlossen.'));let html=t.result||'';try{html=result(html).html;}catch{if(!/^\s*(<!doctype html|<html)/i.test(html))throw new Error(tr('Das Ergebnis enthält keine vollständige HTML-App.'));}if(latest.current){change({value:{...latest.current.value,html},changes:[tr('App-Inhalt aus dem abgeschlossenen Auftrag übernommen.')]});await flush();setVersion('draft');}}
 function editValue(p:Partial<Value>){if(latest.current){change({value:{...latest.current.value,...p},...('html'in p?{changes:[tr('App-Code manuell geändert.')]}:{})});if('html'in p)setVersion('draft');}}
 function flush():Promise<Draft>{const run=async()=>{const d=latest.current;if(!d)throw new Error(tr('Eintrag wird geladen …'));if(equal(d,stored.current))return d;const snapshot={...d,revision:stored.current?.revision||0};const response=await api<Draft>(base+'/app-draft',snapshot,'PUT');stored.current=response;if(latest.current===d){latest.current=response;if(alive.current)setDraft(response);}else if(latest.current){latest.current={...latest.current,revision:response.revision};if(alive.current)setDraft(latest.current);}return response;};const next=queue.current.catch(()=>{}).then(run);queue.current=next;return next;}
 useEffect(()=>{if(!draft||equal(draft,stored.current))return;const timer=setTimeout(()=>{void flush().catch(e=>{if(alive.current)setError(e.message);});},450);return()=>clearTimeout(timer);},[draft]);
 useEffect(()=>{const changed=!!draft&&!equal(draft,stored.current);onDirty(changed||working);const warn=(e:BeforeUnloadEvent)=>{if(changed||working){e.preventDefault();e.returnValue='';}};window.addEventListener('beforeunload',warn);return()=>{window.removeEventListener('beforeunload',warn);onDirty(false);};},[draft,working,onDirty]);
 async function action(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError('');try{await fn();}catch(e){if(alive.current)setError((e as Error).message);}finally{pending.current=false;if(alive.current)setBusy(false);}}
 useEffect(()=>{if(!task||terminal.has(task.state))return;const c=new AbortController();let loading=false;const poll=async()=>{if(loading)return;loading=true;try{const t=await api<Task>('/tasks/'+task.id,undefined,undefined,c.signal);if(c.signal.aborted)return;setTask(t);if(terminal.has(t.state)&&ownTask.current===t.id){ownTask.current='';intent.current={signature:'',key:''};if(t.state==='completed'){const v=result(t.result||'');if(latest.current){change({value:{...latest.current.value,html:v.html},changes:v.changes});await flush();setMode('edit');setVersion('draft');}}else setError(t.error||tr('Erstellung fehlgeschlagen oder gestoppt. Die bisherige Fassung bleibt erhalten.'));}}catch(e){if(!c.signal.aborted)setError((e as Error).message);}finally{loading=false;}};void poll();const timer=setInterval(()=>void poll(),1000);return()=>{c.abort();clearInterval(timer);};},[task?.id,task?.state]);
 useEffect(()=>{if(review)dialog.current?.showModal();},[review]);
 useEffect(()=>{if(discarding)discardDialog.current?.showModal();},[discarding]);
 async function discard(){await flush();await api(base+'/app-draft',{revision:stored.current!.revision},'DELETE');const fresh=await api<Entry>(base);setSaved(fresh);loaded(await api<Draft>(base+'/app-draft'));setDiscarding(false);setVersion('saved');}
 async function reload(){await flush();const fresh=await api<Entry>(base);setSaved(fresh);change({base_revision:fresh.revision});await flush();}
 if(!draft)return <p role="status">{error||tr('Eintrag wird geladen …')}</p>;
 const editing=mode==='edit',showDraft=editing&&version==='draft'&&dirty,html=showDraft?draft.value.html:saved.definition.html||'';
 return <section className="lc-app-editor">
  <button className="text-button lc-app-back" disabled={busy||working} onClick={()=>void action(async()=>{await flush();back();})}>← {tr('Zur Sammlung')}</button>
  <header className="lc-app-heading"><div><p className="eyebrow">{tr('Kleine Apps')}</p><h1>{saved.title}</h1><p className="muted">{saved.description}</p></div>
   <div className="lc-app-segment" aria-label={tr('App-Modus')}>{[['use','Benutzen'],['edit','Bearbeiten']].map(([k,t])=><button key={k} aria-pressed={mode===k} onClick={()=>setMode(k)}>{tr(t)}</button>)}</div>
  </header>
  {error&&<p className="error" role="alert">{error}</p>}
  {!editing&&dirty&&<p className="muted">{tr('Ein Entwurf ist noch offen. Hier benutzt du die gespeicherte App.')}</p>}
  <div className={'lc-app-layout'+(!editing?' using':'')}>
   {editing&&<aside><fieldset disabled={busy||working}>
    <h2 className="lc-app-question"><Sparkles size={17} aria-hidden="true"/>{tr('Was möchtest du ändern?')}</h2>
    <p className="muted">{tr('Beschreibe die Änderung. Lumen erstellt eine Fassung, die du direkt ausprobieren kannst.')}</p>
    <label>{tr('Änderung beschreiben')}<textarea rows={4} maxLength={20000} value={draft.request} onChange={e=>change({request:e.target.value})}/></label>
    <div className="lc-ideas">{['Eingaben verständlich prüfen','Ergebnis übersichtlicher zeigen','Für schmale Fenster anpassen'].map(t=><button key={t} onClick={()=>change({request:tr(t)})}>{tr(t)}</button>)}</div>
    <button className="primary lc-app-generate" disabled={!draft.request.trim()} onClick={()=>void action(async()=>{const d=await flush();const signature=JSON.stringify([d.request,d.value.html]);if(intent.current.signature!==signature)intent.current={signature,key:crypto.randomUUID()};const t=await api<Task>(base+'/app-change',{request:d.request,source:d.value.html,idempotency_key:intent.current.key});ownTask.current=t.id;setTask(t);if(t.state==='completed'){const v=result(t.result||'');change({value:{...d.value,html:v.html},changes:v.changes});await flush();ownTask.current='';intent.current={signature:'',key:''};setVersion('draft');}})}><Sparkles size={16} aria-hidden="true"/>{tr('Änderung ausprobieren')}</button>
    <p className="muted lc-app-privacy">{tr('App-Code und Auftrag gehen an deine eingerichtete KI. Deine Beispieleingaben bleiben in diesem Fenster.')}</p>
    {(dirty||draft.request)&&<div className="lc-app-changes">{dirty&&<><h2>{tr('In deinem Entwurf')}</h2>{draft.changes.length>0&&<ul>{draft.changes.map((c,i)=><li key={i}>{c}</li>)}</ul>}</>}
     <div className="lc-actions"><button className="primary" disabled={!dirty} onClick={()=>void action(async()=>{reviewed.current=await flush();setReview(true);})}>{tr('Änderungen prüfen')}<ArrowRight size={15} aria-hidden="true"/></button><button className="text-button" onClick={()=>setDiscarding(true)}>{tr('Verwerfen')}</button></div>
    </div>}
    <details><summary>{tr('Name & Beschreibung')}</summary><label>{tr('Name')}<input maxLength={160} value={draft.value.title} onChange={e=>editValue({title:e.target.value})}/></label><label>{tr('Beschreibung')}<textarea rows={3} maxLength={2000} value={draft.value.description} onChange={e=>editValue({description:e.target.value})}/></label></details>
    <details><summary>{tr('App-Code bearbeiten')}</summary><label>{tr('App-Inhalt (HTML)')}<textarea className="lc-source" rows={10} maxLength={262144} value={draft.value.html} onChange={e=>editValue({html:e.target.value})}/></label></details>
    <AppVersions base={base} revision={saved.revision} restore={async(value,revision)=>{if(latest.current&&!equal(latest.current.value,valueOf(saved))&&!confirm(tr('Den offenen Entwurf durch die frühere Fassung ersetzen?')))return;change({value,changes:[tr('Frühere Fassung als Entwurf geladen')+' · v'+revision]});await flush();setVersion('draft');}}/>
    <details><summary>{tr('Sammlungsdetails')}</summary>{entry.last_task&&<button onClick={()=>void action(adopt)}>{tr('App aus Auftrag übernehmen')}</button>}<div className="lc-actions"><button onClick={()=>void action(reload)}>{tr('Aktuelle Fassung laden')}</button><button onClick={()=>void action(async()=>{await flush();details();})}>{tr('Sammlungsdetails')}</button></div></details>
   </fieldset>{working&&<button onClick={()=>void action(async()=>{await api('/tasks/'+task!.id+'/cancel',{});})}>{tr('Stoppen')}</button>}</aside>}
   <section className="lc-app-preview" aria-label={tr('Deine App · direkt ausprobieren')}>
    <div className="lc-app-preview-bar">{editing&&<div className="lc-app-segment" aria-label={tr('Vorschaufassung')}>{[['saved','Gespeichert'],['draft','Entwurf']].map(([k,t])=><button key={k} disabled={k==='draft'&&!dirty} aria-pressed={(showDraft?'draft':'saved')===k} onClick={()=>setVersion(k)}>{tr(t)}{k==='saved'&&<small> v{saved.revision}</small>}</button>)}</div>}
     <button className="lc-app-width" aria-label={tr(narrow?'Ganze Breite':'Schmal')} aria-pressed={narrow} onClick={()=>setNarrow(v=>!v)}>{narrow?<Monitor size={17}/>:<Smartphone size={17}/>}</button>
    </div>
    <div className="lc-app-canvas"><AppPreview controls={previewControls} source={html} narrow={narrow} reset={reset} loadUrl={async channel=>{const d=showDraft?await flush():null;return '/api'+base+'/document?channel='+channel+'&draft='+showDraft+'&revision='+(d?.revision||saved.revision);}}/></div>
    <div className="lc-app-preview-foot"><span>{showDraft?tr('Entwurf · Änderungen ausprobieren'):tr('Gespeicherte Fassung')+' · v'+saved.revision}</span><button className="text-button" onClick={()=>setReset(v=>v+1)}>{tr('Beispieleingaben zurücksetzen')}</button></div>
    <AppData revision={saved.revision} base={base} title={saved.title} controls={previewControls} html={html}/>
    <AppChecks base={base} source={html} controls={previewControls} repair={request=>{setMode('edit');change({request});}}/>
    <p className="muted lc-app-input-note">{tr('Eingaben bleiben nur während dieser geöffneten App erhalten. Gespeichert wird der App-Code.')}</p>
   </section>
  </div>
  <p role="status" className="muted lc-app-status">{working?tr('Lumen erstellt deinen Entwurf …'):tr(dirty?'Entwurf · noch nicht übernommen':'Gespeicherte Fassung')}</p>
  {review&&<dialog className="lc-dialog lc-app-review" aria-labelledby="lc-app-review-title" ref={dialog} onCancel={()=>setReview(false)}><h2 id="lc-app-review-title">{tr('Neue App-Fassung übernehmen')}</h2>{error&&<p role="alert" className="error">{error}</p>}<p>{tr('Prüfe die tatsächlichen Änderungen. Beim Benutzen gilt danach diese Fassung.')}</p>
   <ul>{reviewed.current?.changes.map((c,i)=><li key={i}>{c}</li>)}</ul>
   <div className="lc-review-columns"><section><h3>{tr('Bisher')}</h3><strong>{saved.title}</strong><p>{saved.description}</p></section><section><h3>{tr('Neu')}</h3><strong>{reviewed.current?.value.title}</strong><p>{reviewed.current?.value.description}</p></section></div>
   <details><summary>{tr('App-Inhalt (HTML)')}</summary><div className="lc-review-columns"><section><h3>{tr('Bisher')}</h3><pre>{saved.definition.html}</pre></section><section><h3>{tr('Neu')}</h3><pre>{reviewed.current?.value.html}</pre></section></div></details>
   <div className="lc-actions"><button disabled={busy} onClick={()=>setReview(false)}>{tr('Zurück')}</button><button disabled={busy} className="primary" onClick={()=>void action(async()=>{const d=reviewed.current!;if(!equal(d,latest.current))throw new Error(tr('Der Entwurf wurde während der Prüfung geändert. Bitte erneut prüfen.'));const e=await api<Entry>(base+'/app-commit',{revision:saved.revision,draft_revision:d.revision});setSaved(e);loaded(await api<Draft>(base+'/app-draft'));setVersion('saved');setReview(false);})}>{tr('Version speichern')}</button></div></dialog>}
  {discarding&&<dialog className="lc-dialog" aria-labelledby="lc-app-discard-title" ref={discardDialog} onCancel={()=>setDiscarding(false)}><h2 id="lc-app-discard-title">{tr('Verwerfen')}</h2>{error&&<p className="error" role="alert">{error}</p>}<p>{tr('Diesen Entwurf verwerfen? Die gespeicherte App und deine Beispieleingaben bleiben erhalten.')}</p><div className="lc-actions"><button disabled={busy} onClick={()=>setDiscarding(false)}>{tr('Zurück')}</button><button disabled={busy||working} className="primary" onClick={()=>void action(discard)}>{tr('Verwerfen')}</button></div></dialog>}
 </section>;
}
