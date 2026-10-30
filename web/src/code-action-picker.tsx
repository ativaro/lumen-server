import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import type {Entry} from './code-library';
import {aiActions} from './code-ai-action';
import {makeNode,names,toolNode,type TreeNode} from './code-sentence-plan';

export type BlockCatalog={kinds:Record<string,{title:string;group:string;description:string}>;triggers:Record<string,unknown>;legacy_version2:{kinds:string[]}};
export function useBlockCatalog(){
 const [catalog,setCatalog]=useState<BlockCatalog|null>(null),[error,setError]=useState(''),[retry,setRetry]=useState(0);
 useEffect(()=>{const c=new AbortController();setError('');void api<BlockCatalog>('/code-library/capabilities',undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setCatalog(v);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[retry]);
 return {catalog,error,reload:()=>setRetry(v=>v+1)};
}

export function ActionPicker({catalog,version,routine,select}:{catalog:BlockCatalog;version:2|3;routine:boolean;select:(node:TreeNode)=>void}){
 const [query,setQuery]=useState(''),[tools,setTools]=useState<Entry[]>([]),[next,setNext]=useState<number|null>(null),[error,setError]=useState(''),[loading,setLoading]=useState(false),[reading,setReading]=useState(false),[retry,setRetry]=useState(0);
 const listRequest=useRef<AbortController|null>(null),toolRequest=useRef<AbortController|null>(null);
 useEffect(()=>{const c=new AbortController();listRequest.current=c;setTools([]);setNext(null);setError('');
  if(version!==3)return()=>c.abort();setLoading(true);
  const timer=setTimeout(()=>void load(0,c),120);
  return()=>{clearTimeout(timer);c.abort();toolRequest.current?.abort();};
 },[query,retry,version]);
 async function load(offset:number,c:AbortController){
  setLoading(true);
  try{const params=new URLSearchParams({kind:'tool',query,offset:String(offset)});const page=await api<{items:Entry[];next:number|null}>('/code-library?'+params,undefined,undefined,c.signal);if(!c.signal.aborted){setTools(old=>offset?[...old,...page.items]:page.items);setNext(page.next);}}
  catch(e){if(!c.signal.aborted)setError(tr((e as Error).message));}finally{if(!c.signal.aborted)setLoading(false);}
 }
 async function copy(tool:Entry){
  toolRequest.current?.abort();const c=new AbortController();toolRequest.current=c;setReading(true);setError('');
  try{const current=await api<Entry>('/code-library/'+tool.id,undefined,undefined,c.signal);if(c.signal.aborted)return;
   if(current.id!==tool.id||current.revision!==tool.revision)throw Error(tr('Das Werkzeug wurde geändert. Bitte neu laden.'));
   const n=toolNode(current);n.title=current.title+' · '+tr('Version')+' '+current.revision;select(n);
  }catch(e){if(!c.signal.aborted)setError(tr((e as Error).message));}finally{if(!c.signal.aborted)setReading(false);}
 }
 const matching=Object.entries(catalog.kinds).filter(([kind,item])=>names[kind]&&!['manual','end_each','tool'].includes(kind)&&(version===3?kind!=='if_pdf':catalog.legacy_version2.kinds.includes(kind))&&(!routine||!['condition','choose','for_each','ai_check'].includes(kind))&&[tr(item.title),tr(item.description),tr(item.group)].some(s=>s.toLocaleLowerCase().includes(query.toLocaleLowerCase())));
 const presets=catalog.kinds.ai?aiActions.filter(action=>(tr(action.title)+' '+tr(action.prompt)).toLocaleLowerCase().includes(query.toLocaleLowerCase())):[];
 return <section className="ls-catalog" aria-label={tr('Aktionen wählen')}>
  <label>{tr('Aktion oder Werkzeug suchen')}<input type="search" autoFocus disabled={reading} maxLength={200} value={query} onChange={e=>setQuery(e.target.value)}/></label>
  {catalog.kinds.ai&&<section><h3>{tr('Mit Lumen verarbeiten')}</h3><div className="ls-catalog-grid">{presets.map(action=><button type="button" className="ls-catalog-choice" key={action.id} disabled={reading} onClick={()=>select({...makeNode('ai'),title:tr(action.title),config:tr(action.prompt)})}><strong>{tr(action.title)}</strong><span>{tr(action.prompt)}</span></button>)}</div></section>}
  {['Verarbeiten','Steuern','Handeln'].map(group=>{const rows=matching.filter(([,v])=>v.group===group);return rows.length>0&&<section key={group}><h3>{tr(group)}</h3><div className="ls-catalog-grid">{rows.map(([kind,item])=><button type="button" className="ls-catalog-choice" key={kind} disabled={reading} onClick={()=>select({...makeNode(kind),title:tr(item.title)})}><strong>{tr(item.title)}</strong><span>{tr(item.description)}</span></button>)}</div></section>;})}
  {!matching.length&&!presets.length&&<p>{tr('Keine passende Aktion gefunden.')}</p>}
  {version===3&&<section><h3>{tr('Aus meinen Werkzeugen')}</h3><p className="muted">{tr('Das gespeicherte Werkzeug bleibt verknüpft. Lumen führt die gewählte Fassung mit verfügbaren Tools aus; Änderungen brauchen einen neuen Test.')}</p><div className="ls-catalog-grid">{tools.map(tool=><button type="button" className="ls-catalog-choice" key={tool.id} disabled={reading} onClick={()=>void copy(tool)}><strong>{tool.title}</strong><span>{tr('Version')} {tool.revision}</span></button>)}</div>{loading?<p role="status">{tr('Werkzeuge werden geladen …')}</p>:!tools.length&&<p>{tr('Keine passenden Werkzeuge.')}</p>}{next!==null&&<button type="button" disabled={loading||reading} onClick={()=>{const c=listRequest.current;if(c&&!c.signal.aborted)void load(next,c);}}>{tr('Weitere Werkzeuge laden')}</button>}</section>}
  {reading&&<p role="status">{tr('Werkzeugfassung wird geprüft …')}</p>}{error&&<p className="error" role="alert">{error} <button type="button" disabled={reading} onClick={()=>setRetry(v=>v+1)}>{tr('Neu laden')}</button></p>}
 </section>;
}
