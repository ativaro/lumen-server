import {ArrowLeft,Code2,Monitor} from 'lucide-react';
import {tr} from './i18n';
import type {Entry} from './code-library';
import {ResultReview,useApplicationResults} from './code-result-review';
import {useEffect,useState} from 'react';
import {api} from './api';
import {CodePreview} from './code-preview';

export function PublishedCodeApp({entry,back,openCode}:{entry:Entry;back:()=>void;openCode:(id:string)=>void}){
 const base='/code-library/'+entry.id;
 const applicationOffers=useApplicationResults(entry.id);
 const [execution,setExecution]=useState<{target:string;available:boolean;items:{id:string;title:string}[]}|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 useEffect(()=>{const c=new AbortController();void api(base+'/runtime/execution',undefined,undefined,c.signal).then(setExecution).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[base]);
 return <section className="cs-private-app"><header className="cs-heading"><div><p className="eyebrow">{tr('Meine Apps')}</p><h1>{entry.title}</h1><p className="cs-meta">{tr('Deine vollständige Anwendung mit eigenen Dateien und gespeicherten Eingaben.')}</p></div><div className="cs-actions"><button onClick={back}><ArrowLeft size={16}/>{tr('Zur Sammlung')}</button><button onClick={()=>openCode(entry.definition.code_entry)}><Code2 size={16}/>{tr('Mit OpenCode bearbeiten')}</button></div></header><div className="cs-pane">{error&&<p role="alert">{error}</p>}
 <CodePreview base={base+'/runtime'} entry={entry.id} enabled={true} external={!!execution?.available} onError={setError} startServer={async()=>{await api(base+'/runtime/launch',{});}}/>
 {execution&&<details><summary>{tr('Build & Test')}</summary><label>{tr('Befehle ausführen auf')}<select disabled={busy} value={execution.target} onChange={async event=>{setBusy(true);setError('');try{setExecution(await api(base+'/runtime/execution',{target:event.target.value}));}catch(cause){setError((cause as Error).message);}finally{setBusy(false);}}}><option value="">{tr('Lumens Rechner')}</option>{execution.items.map(item=><option key={item.id} value={item.id}>{item.title}</option>)}</select></label></details>}
 {window.lumenCodeHost&&<><p>{tr('Auf Lumen Desktop kannst du die App auch im eigenen Browserbereich öffnen.')}</p><button className="primary" onClick={()=>window.lumenCodeHost?.openPreview(entry.id)}><Monitor size={17}/>{tr('App öffnen')}</button></>}{applicationOffers.map(offer=><ResultReview key={offer.id} base={base+'/runtime'} title={offer.title} text={offer.body} initialKind={offer.kind}/>)}</div></section>;
}
