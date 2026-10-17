import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import type {Field,PreviewControls} from './code-app-preview';

type Example={id:string;name:string;expect:string;fields:Field[]};
type Examples={revision:number;cases:Example[]};
export function AppChecks({base,source,controls,repair}:{base:string;source:string;controls:React.RefObject<PreviewControls|null>;repair:(request:string)=>void}){
 const [examples,setExamples]=useState<Examples|null>(null),[name,setName]=useState(''),[expect,setExpect]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const [results,setResults]=useState<Record<string,{source:string;example:string;text:string;pass:boolean}>>({});
 const pending=useRef(false),alive=useRef(true);
 useEffect(()=>{alive.current=true;const c=new AbortController();void api<Examples>(base+'/app-tests',undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setExamples(v);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>{alive.current=false;c.abort();};},[base]);
 async function action(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError('');try{await fn();}catch(e){if(alive.current)setError((e as Error).message);}finally{pending.current=false;if(alive.current)setBusy(false);}}
 async function save(value:Example[]){const saved=await api<Examples>(base+'/app-tests',{revision:examples!.revision,cases:value},'PUT');if(alive.current)setExamples(saved);}
 return <details className="lc-app-checks"><summary>{tr('Prüfbeispiele')}</summary><p className="muted">{tr('Speichere bewusst gewählte Beispieleingaben und einen erwarteten Text. Keine Passwörter oder persönlichen Daten verwenden. Der Test nutzt die angezeigte App-Fassung und verändert ihre Eingabefelder.')}</p>
 {error&&<p className="error" role="alert">{error}</p>}
 <fieldset disabled={busy||!examples}><label>{tr('Name des Beispiels')}<input maxLength={160} value={name} onChange={e=>setName(e.target.value)}/></label><label>{tr('Erwarteter Text im Ergebnis')}<input maxLength={2000} value={expect} onChange={e=>setExpect(e.target.value)}/></label>
 <button disabled={!source.trim()||!name.trim()||!expect.trim()||!examples||examples.cases.length>=5} onClick={()=>void action(async()=>{if(!controls.current)throw Error(tr('Bitte warten, bis die App-Vorschau bereit ist.'));const current=await controls.current.inspect();await save([...examples!.cases,{id:crypto.randomUUID(),name:name.trim(),expect:expect.trim(),fields:current.fields}]);setName('');setExpect('');})}>{tr('Aktuelle Eingaben als Beispiel speichern')}</button>
 {examples?.cases.map(c=>{const r=results[c.id],stale=r&&(r.source!==source||r.example!==JSON.stringify(c));return <section key={c.id} className="lc-check-result"><h3>{c.name}</h3><p>{tr('Erwartet')}: {c.expect}</p><p role="status">{tr(!r?'Noch nicht geprüft':stale?'Fassung geändert · erneut prüfen':r.pass?'Erwartung erfüllt':'Erwarteter Text fehlt')}</p>
 <div className="lc-actions"><button disabled={!source.trim()} onClick={()=>void action(async()=>{if(!controls.current)throw Error(tr('Bitte warten, bis die App-Vorschau bereit ist.'));const observed=await controls.current.inspect(c.fields);if(alive.current)setResults(old=>({...old,[c.id]:{source,example:JSON.stringify(c),text:observed.text,pass:observed.text.includes(c.expect)}}));})}>{tr('Beispiel prüfen')}</button><button onClick={()=>void action(()=>save(examples.cases.filter(v=>v.id!==c.id)))}>{tr('Entfernen')}</button>{r&&!r.pass&&!stale&&<button onClick={()=>repair(tr('Korrigiere die App, damit das Prüfbeispiel dieses Ergebnis zeigt')+': '+c.expect)}>{tr('Reparatur vorbereiten')}</button>}</div>
 {r&&<details><summary>{tr('Tatsächliches Ergebnis')}</summary><pre className="lc-test-result">{r.text}</pre></details>}</section>;})}</fieldset>
 </details>;
}

export function AppVersions({base,revision,restore}:{base:string;revision:number;restore:(value:{title:string;description:string;html:string},revision:number)=>Promise<void>}){
 const [rows,setRows]=useState<{revision:number;created:string}[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const pending=useRef(false),alive=useRef(true);
 useEffect(()=>{alive.current=true;const c=new AbortController();void api<typeof rows>(base+'/app-versions',undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setRows(v);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>{alive.current=false;c.abort();};},[base,revision]);
 return <details><summary>{tr('Frühere App-Fassungen')}</summary><p className="muted">{tr('Die letzten zehn ersetzten Fassungen bleiben erhalten. Laden erstellt einen Entwurf; erst nach Prüfung wird er übernommen.')}</p>{error&&<p className="error" role="alert">{error}</p>}
 {!rows.length&&<p>{tr('Noch keine frühere App-Fassung gespeichert.')}</p>}{rows.map(r=><div className="lc-actions" key={r.revision}><span>{tr('Version')} {r.revision} · {new Date(r.created).toLocaleString()}</span><button disabled={busy} onClick={()=>{if(pending.current)return;pending.current=true;setBusy(true);setError('');void api<{title:string;description:string;html:string}>(base+'/app-versions/'+r.revision).then(v=>restore(v,r.revision)).catch(e=>{if(alive.current)setError(e.message);}).finally(()=>{pending.current=false;if(alive.current)setBusy(false);});}}>{tr('Als Entwurf laden')}</button></div>)}</details>;
}
